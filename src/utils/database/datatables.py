import sqlite3

from sqlalchemy import Column, Integer, String, ForeignKey, CheckConstraint, Index, UniqueConstraint, text, DDL, event, func, and_
from sqlalchemy.engine import Engine
from sqlalchemy.orm import declarative_base, foreign, relationship, validates
from utils.common.language_names import clean_language
from utils.common.origin_names import clean_origin
from utils.common.normalizer import composed

Base = declarative_base()

# Text columns stored only in Unicode NFC (normalizer.composed()): YouTube
# titles and macOS file names bring decomposed letters, which look the same
# but defeat external searches. The validators below compose every ORM write;
# Clean names composes rows stored before (decomposed_names()).
COMPOSED_FIELDS = {
    "artists": ("name", "origin", "synonyms", "name_latin"),
    "songs": ("title", "title_latin", "other_titles", "album", "genre"),
    "albums": ("title", "title_latin"),
    "projects": ("name", "aliases", "channels"),
    "soundtrack_works": ("name", "aliases"),
}


# SQLite's own lower() changes only A-Z, so `func.lower(Artist.name) ==
# name.lower()` never found "Ørganek" ("ørganek" in Python) and the import
# added a second one (2026-12-03); "Łona", "Кино" the same. Python's lower()
# instead, on every SQLite connection (no index uses lower()).
@event.listens_for(Engine, "connect")
def _unicode_lower(dbapi_connection, _record):
    if isinstance(dbapi_connection, sqlite3.Connection):
        dbapi_connection.create_function("lower", 1, lambda s: None if s is None else str(s).lower(),
                                         deterministic=True)



# --------------------
# Artist table
# --------------------
class Artist(Base):
    __tablename__ = "artists"

    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)
    origin = Column(String)
    synonyms = Column(String)
    name_latin = Column(String)  # Latin form of a non-Latin name (migration 0011), see latin_names.py
    # 1 = Leina Radio keeps the artist's songs off its showcase (migration 0028), see showcase.py
    showcase_hidden = Column(Integer, nullable=False, default=0, server_default="0")

    songs = relationship("Song", back_populates="artist")
    covered_songs = relationship("Song", primaryjoin="foreign(Song.covered_artist_id) == Artist.id",
                                 back_populates="covered_artist")
    albums = relationship("Album", back_populates="artist")
    additional_song_links = relationship(
        "AdditionalSongArtist", back_populates="artist", cascade="all, delete-orphan"
    )

    @validates(*COMPOSED_FIELDS["artists"])
    def _compose(self, key, value):
        # One form per country on every write - utils/common/origin_names.py
        return clean_origin(value) if key == "origin" else composed(value)


# --------------------
# Song table
# --------------------
class Song(Base):
    __tablename__ = "songs"

    id = Column(Integer, primary_key=True)
    title = Column(String, nullable=False)
    title_latin = Column(String)  # Latin form of a non-Latin title (migration 0011)
    album = Column(String)   # NEW
    year = Column(Integer)
    language = Column(String)
    youtube_video_id = Column(String)  # NEW — manual override, see search_video()
    spotify_url = Column(String)  # album/track page set by hand, read by Years - see spotify_fetcher
    # The official music video, only a link to open (migration 0012) - never played or matched
    music_video_youtube_id = Column(String)
    # Genres, comma-separated, main one first (migration 0013) - see utils/database/genres.py
    genre = Column(String)
    # NULL = a song, else constants.SONG_KINDS (migration 0014) - see utils/database/song_kinds.py
    kind = Column(String)

    artist_id = Column(Integer, ForeignKey("artists.id"), nullable=False)
    # Album row of `album` (migrations 0006/0007). Kept in step with `album` by
    # utils.database.albums - don't set it by hand, change `album` instead.
    album_id = Column(Integer, ForeignKey("albums.id"), index=True)
    track_number = Column(Integer)  # position on the album, NULL = unknown
    disc_number = Column(Integer)   # NULL = 1 / unknown
    # The series a recording was made for (migration 0019) - see utils/database/projects.py
    project_id = Column(Integer, ForeignKey("projects.id"), index=True)
    # The artist this is a cover of (migration 0020) - see utils/database/covers.py. No ForeignKey
    # here, unlike the migration: a second one onto artists makes every join(Artist) ambiguous
    covered_artist_id = Column(Integer, index=True)
    # The original's title, when it differs or no artist can be named (migration 0021)
    covered_title = Column(String)
    # 1 = a translated cover, with words of its own in another language (migration 0026)
    cover_translated = Column(Integer)
    # A live / remix / acoustic... version (migration 0022) - see utils/database/versions.py.
    # NULL kind = not a version; version_of = the original song, when music.db has it
    version_kind = Column(String)
    version_label = Column(String)
    version_of = Column(Integer, index=True)
    # Other titles, ";"-separated (migration 0023) - see utils/database/other_titles.py
    other_titles = Column(String)

    artist = relationship("Artist", back_populates="songs")
    album_entry = relationship("Album", back_populates="songs")
    project = relationship("Project", back_populates="songs")
    covered_artist = relationship("Artist", primaryjoin="foreign(Song.covered_artist_id) == Artist.id",
                                  back_populates="covered_songs")
    # No ForeignKey here either (the migration has one): a second path onto songs makes
    # joins from other tables ambiguous
    original = relationship("Song", primaryjoin="foreign(Song.version_of) == Song.id", remote_side="Song.id",
                            viewonly=True)
    # Only multi-artist songs have rows here - `artist` stays the primary one.
    # Use utils.database.song_artists helpers rather than reading this directly.
    additional_artist_links = relationship(
        "AdditionalSongArtist", back_populates="song", cascade="all, delete-orphan"
    )

    @validates(*COMPOSED_FIELDS["songs"])
    def _compose(self, _key, value):
        return composed(value)

    # One spelling per language on every write - utils/common/language_names.py
    @validates("language")
    def _clean_language(self, _key, value):
        return clean_language(value)


# --------------------
# Soundtrack works: films, games, anime, series an artist name may be (migration 0025)
# --------------------
class SoundtrackWork(Base):
    __tablename__ = "soundtrack_works"

    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False, unique=True)
    aliases = Column(String)  # other spellings, comma-separated

    @validates(*COMPOSED_FIELDS["soundtrack_works"])
    def _compose(self, _key, value):
        return composed(value)


# --------------------
# Projects: series and compilations recordings were made for (migration 0019)
# --------------------
class Project(Base):
    __tablename__ = "projects"

    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False, unique=True)
    aliases = Column(String)   # other spellings, comma-separated
    channels = Column(String)  # YouTube channels publishing it that aren't its artists, comma-separated

    songs = relationship("Song", back_populates="project")

    @validates(*COMPOSED_FIELDS["projects"])
    def _compose(self, _key, value):
        return composed(value)


# --------------------
# Additional artists of a multi-artist song (migration 0003)
# --------------------
class AdditionalSongArtist(Base):
    __tablename__ = "additional_song_artists"
    __table_args__ = (
        CheckConstraint("role IN ('main', 'feat')", name="ck_additional_song_artists_role"),
        Index("ix_additional_song_artists_artist_id", "artist_id"),
    )

    song_id = Column(Integer, ForeignKey("songs.id"), primary_key=True)
    artist_id = Column(Integer, ForeignKey("artists.id"), primary_key=True)
    role = Column(String, nullable=False)  # ADDITIONAL_ARTIST_ROLES in constants.py

    song = relationship("Song", back_populates="additional_artist_links")
    artist = relationship("Artist", back_populates="additional_song_links")

# --------------------
# Albums (migration 0005) and where their covers come from (0008)
# --------------------
class Album(Base):
    __tablename__ = "albums"
    __table_args__ = (
        CheckConstraint(
            "type IN ('album', 'ep', 'single', 'compilation', 'soundtrack')",
            name="ck_albums_type",
        ),
        CheckConstraint("total_tracks > 0", name="ck_albums_total_tracks"),
    )

    id = Column(Integer, primary_key=True)
    title = Column(String, nullable=False)
    title_latin = Column(String)  # Latin form of a non-Latin title (migration 0011)
    artist_id = Column(Integer, ForeignKey("artists.id"), index=True)  # NULL = various artists
    year = Column(Integer)
    type = Column(String)  # ALBUM_TYPES in constants.py, NULL = not known
    # External ids, so a later fetcher finds covers / track lists without searching again
    musicbrainz_release_group_id = Column(String)
    itunes_collection_id = Column(Integer)
    deezer_album_id = Column(Integer)
    spotify_album_id = Column(String)
    # Tracks in all, every disc counted (migration 0029, utils/database/album_tracks.py); NULL = not known
    total_tracks = Column(Integer)

    artist = relationship("Artist", back_populates="albums")
    songs = relationship("Song", back_populates="album_entry")
    covers = relationship("AlbumCover", back_populates="album", cascade="all, delete-orphan")

    @validates(*COMPOSED_FIELDS["albums"])
    def _compose(self, _key, value):
        return composed(value)


class AlbumCover(Base):
    __tablename__ = "album_covers"
    __table_args__ = (
        CheckConstraint(
            "source IN ('file', 'itunes', 'deezer', 'musicbrainz', 'youtube', 'manual')",
            name="ck_album_covers_source",
        ),
        CheckConstraint("status IN ('found', 'missing')", name="ck_album_covers_status"),
    )

    album_id = Column(Integer, ForeignKey("albums.id"), primary_key=True)
    source = Column(String, primary_key=True)  # ALBUM_COVER_SOURCES in constants.py
    url = Column(String)   # remote sources
    path = Column(String)  # 'file'/'manual': relative to the covers directory
    width = Column(Integer)
    height = Column(Integer)
    bytes = Column(Integer)
    status = Column(String, nullable=False)
    checked_at = Column(String, nullable=False, server_default=text("(datetime('now'))"))

    album = relationship("Album", back_populates="covers")

# --------------------
# Song ids that stopped existing (migration 0009) - see utils/database/song_references.py
# --------------------
class SongIdChange(Base):
    __tablename__ = "song_id_changes"

    id = Column(Integer, primary_key=True, autoincrement=True)
    old_song_id = Column(Integer, nullable=False, index=True)
    new_song_id = Column(Integer)  # the song kept by a merge; NULL = deleted
    changed_at = Column(String, nullable=False, server_default=text("(datetime('now'))"))

# --------------------
# YouTube videos found bad (migration 0010), read by the phone client too -
# see utils/database/inbox_requests.py
# --------------------
class BadYoutubeVideo(Base):
    __tablename__ = "bad_youtube_videos"

    id = Column(Integer, primary_key=True)
    video_id = Column(String, nullable=False)
    song_id = Column(Integer, index=True)  # NULL = bad for every song
    reason = Column(String, nullable=False)  # constants.BAD_VIDEO_REASONS
    marked_at = Column(String, nullable=False, server_default=text("(datetime('now'))"))

Index("ux_bad_youtube_videos", BadYoutubeVideo.video_id, func.ifnull(BadYoutubeVideo.song_id, 0), unique=True)

# Same trigger as migration 0010, so a database made by create_all() keeps
# song_id current through merges and deletions too. Hung on song_id_changes,
# the table it fires on, which has to exist first.
event.listen(SongIdChange.__table__, "after_create", DDL("""
CREATE TRIGGER IF NOT EXISTS bad_youtube_videos_follow_songs
AFTER INSERT ON song_id_changes
BEGIN
	UPDATE OR IGNORE bad_youtube_videos SET song_id = NEW.new_song_id
		WHERE song_id = NEW.old_song_id AND NEW.new_song_id IS NOT NULL;
	DELETE FROM bad_youtube_videos WHERE song_id = NEW.old_song_id;
END
"""))

# --------------------
# Songs Leina Radio asked to have added that the owner turned down (migration
# 0015), read by the phone client too - see utils/database/inbox_song_requests.py
# --------------------
class RejectedSongRequest(Base):
    __tablename__ = "rejected_song_requests"

    id = Column(Integer, primary_key=True)
    artist = Column(String)  # as requested; NULL = the request had none
    title = Column(String, nullable=False)
    youtube_video_id = Column(String)
    spotify_track_id = Column(String)
    rejected_at = Column(String, nullable=False, server_default=text("(datetime('now'))"))


# --------------------
# Whole albums Leina Radio asked to have added that the owner turned down
# (migration 0029), read by the phone client too - see
# utils/database/inbox_album_requests.py
# --------------------
class RejectedAlbumRequest(Base):
    __tablename__ = "rejected_album_requests"

    id = Column(Integer, primary_key=True)
    artist = Column(String, nullable=False)  # as requested
    album = Column(String, nullable=False)
    spotify_album_id = Column(String)
    rejected_at = Column(String, nullable=False, server_default=text("(datetime('now'))"))


# --------------------
# How long a YouTube video is (migration 0017), by video id - read by Leina
# Radio too. utils/database/video_durations.py
# --------------------
class YoutubeVideoDuration(Base):
    __tablename__ = "youtube_video_durations"

    video_id = Column(String, primary_key=True)
    duration_s = Column(Integer, CheckConstraint("duration_s > 0"), nullable=False)
    fetched_at = Column(String, nullable=False, server_default=text("(datetime('now'))"))


# --------------------
# Where a YouTube video's music starts and ends (migration 0030), by video id -
# read by Leina Radio. utils/database/recording_trims.py
# --------------------
class YoutubeVideoTrim(Base):
    __tablename__ = "youtube_video_trims"

    video_id = Column(String, primary_key=True)
    start_ms = Column(Integer)  # None = at the very start
    end_ms = Column(Integer)  # None = at the very end
    set_at = Column(String, nullable=False)
    set_by_owner = Column(Integer)  # 1 = the owner's: Leina Radio's never replace it


# --------------------
# The songs inside a YouTube video (migration 0031), by video id - read by
# Leina Radio. utils/database/recording_tracklists.py
# --------------------
class YoutubeVideoTrack(Base):
    __tablename__ = "youtube_video_tracks"

    video_id = Column(String, primary_key=True)
    start_ms = Column(Integer, primary_key=True)
    song_id = Column(Integer, index=True)  # NULL = not in music.db
    title = Column(String, nullable=False)  # as typed, like artist
    artist = Column(String)
    muted = Column(Integer)  # 1 = the upload has no sound there


class YoutubeVideoTracklist(Base):
    __tablename__ = "youtube_video_tracklists"

    video_id = Column(String, primary_key=True)
    set_at = Column(String, nullable=False)
    set_by_owner = Column(Integer)  # 1 = the owner's: Leina Radio's never replace it

# Same trigger as migration 0031 (see bad_youtube_videos_follow_songs above)
event.listen(SongIdChange.__table__, "after_create", DDL("""
CREATE TRIGGER IF NOT EXISTS youtube_video_tracks_follow_songs
AFTER INSERT ON song_id_changes
BEGIN
	UPDATE youtube_video_tracks SET song_id = NEW.new_song_id WHERE song_id = NEW.old_song_id;
END
"""))


# --------------------
# A song's YouTube videos other than its own link (migration 0018), by video
# id - read by Leina Radio too, to recognise a played video.
# utils/database/additional_videos.py
# --------------------
class AdditionalYoutubeVideo(Base):
    __tablename__ = "additional_youtube_videos"

    video_id = Column(String, primary_key=True)
    song_id = Column(Integer, nullable=False, index=True)
    source = Column(String, nullable=False)  # constants.ADDITIONAL_VIDEO_SOURCES
    added_at = Column(String, nullable=False, server_default=text("(datetime('now'))"))

# Same trigger as migration 0018 (see bad_youtube_videos_follow_songs above)
event.listen(SongIdChange.__table__, "after_create", DDL("""
CREATE TRIGGER IF NOT EXISTS additional_youtube_videos_follow_songs
AFTER INSERT ON song_id_changes
BEGIN
	UPDATE additional_youtube_videos SET song_id = NEW.new_song_id
		WHERE song_id = NEW.old_song_id AND NEW.new_song_id IS NOT NULL;
	DELETE FROM additional_youtube_videos WHERE song_id = NEW.old_song_id;
END
"""))


# --------------------
# Songs Leina Radio asked to have added that MusicDatabase settled as one of
# its songs (migration 0024), read by the phone client too - see
# utils/database/inbox_song_requests.py
# --------------------
class SettledSongRequest(Base):
    __tablename__ = "settled_song_requests"

    id = Column(Integer, primary_key=True)
    artist = Column(String)  # as requested; NULL = the request had none
    title = Column(String, nullable=False)
    youtube_video_id = Column(String)
    spotify_track_id = Column(String)
    song_id = Column(Integer, nullable=False, index=True)
    settled_at = Column(String, nullable=False, server_default=text("(datetime('now'))"))

# Same trigger as migration 0024 (see bad_youtube_videos_follow_songs above)
event.listen(SongIdChange.__table__, "after_create", DDL("""
CREATE TRIGGER IF NOT EXISTS settled_song_requests_follow_songs
AFTER INSERT ON song_id_changes
BEGIN
	UPDATE settled_song_requests SET song_id = NEW.new_song_id
		WHERE song_id = NEW.old_song_id AND NEW.new_song_id IS NOT NULL;
	DELETE FROM settled_song_requests WHERE song_id = NEW.old_song_id;
END
"""))


# --------------------
# Latin forms of names per transliteration method (migration 0027) - see
# utils/database/transliterations.py. row_id is the id of a row of table_name
# (artists / songs / albums), no ForeignKey: it points at three tables.
# --------------------
class NameTransliteration(Base):
    __tablename__ = "name_transliterations"
    # AUTOINCREMENT: the triggers delete rows the ORM may still hold, so an id is never handed out again
    __table_args__ = (UniqueConstraint("table_name", "row_id", "column_name", "method"), {"sqlite_autoincrement": True})

    id = Column(Integer, primary_key=True)
    table_name = Column(String, nullable=False)
    row_id = Column(Integer, nullable=False)
    column_name = Column(String, nullable=False)
    method = Column(String, nullable=False)  # constants.TRANSLITERATION_METHODS
    value = Column(String, nullable=False)
    source = Column(String, nullable=False)  # constants.TRANSLITERATION_SOURCE_*

    @validates("value")
    def _compose(self, key, value):
        return composed(value)


# An artist's forms of its name, searched like its synonyms
# (latin_names.artist_match_synonyms()); loaded with the artists, one query
Artist.transliterations = relationship(
    NameTransliteration, viewonly=True, lazy="selectin", order_by=NameTransliteration.method,
    primaryjoin=lambda: and_(foreign(NameTransliteration.row_id) == Artist.id,
                             NameTransliteration.table_name == "artists",
                             NameTransliteration.column_name == "name"))

# Same triggers as migration 0027, each on the table it watches
for _table, _column in ((Artist.__table__, "name"), (Song.__table__, "title"), (Album.__table__, "title")):
    event.listen(_table, "after_create", DDL(f"""
CREATE TRIGGER IF NOT EXISTS name_transliterations_{_table.name[:-1]}_deleted
AFTER DELETE ON {_table.name}
BEGIN
	DELETE FROM name_transliterations WHERE table_name = '{_table.name}' AND row_id = OLD.id;
END
"""))
    event.listen(_table, "after_create", DDL(f"""
CREATE TRIGGER IF NOT EXISTS name_transliterations_{_table.name[:-1]}_renamed
AFTER UPDATE OF {_column} ON {_table.name} WHEN OLD.{_column} IS NOT NEW.{_column}
BEGIN
	DELETE FROM name_transliterations
		WHERE table_name = '{_table.name}' AND row_id = OLD.id AND column_name = '{_column}' AND source = 'romanize';
END
"""))


song_categories = [
    "title",
    "artist name",
    "album",
    "year",
    "language",
    "artist origin",
    "tag",
    "artist id"
]

search_only_categories = [
    "name",
    "full album",  # rows with songs.kind = full_album; the query may be empty
]

artist_categories = [
    "artist name",
    "artist origin",
    "artist id"
]

