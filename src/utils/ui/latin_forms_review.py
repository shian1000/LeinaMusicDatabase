"""Manage database -> "Fill in Latin forms": every artist / album / song
whose name has non-Latin letters and no Latin form yet (utils/database/
latin_names.py). First one checkbox list of the automatic suggestions to
accept - ticked at first those whose transcription the alphabet, the song's
language or the letters settle, which the "latin_forms" automation rule
takes - then, if wanted, the rest one by one - kanji and the like have no
suggestion and need typing. Nothing is stored that the owner didn't tick
or type, or a rule took; a name left without one (unticked and not
remembered as having none, left empty, the automation) waits in the owner's
pending questions (Manage database -> "Pending questions")."""

import questionary
from sqlalchemy.orm import object_session
from utils.ui.prompts import ask_yes_no, tick_items, type_each, unattended_now

from utils.database.database_sessions import open_and_set_global_database_sessions, submit_global_database_session
from utils.database.latin_names import (
    ALBUM,
    ARTIST,
    SONG,
    LatinCandidate,
    latin_of,
    missing_latin_forms,
    name_of,
    set_latin_form,
    suggest_latin_for,
)
from utils.common.output import escape, review_header, show
from utils.database.done_checks import Question, done_ids, mark_done

_KIND_LABELS = {ARTIST: "Artists", ALBUM: "Albums", SONG: "Songs"}


# romanize.latin_basis()'s second part, as the list says it
_SETTLED_BY = {"alphabet": "", "language": "the song's language", "artist_songs": "artist's songs",
               "letters": "its letters", "artist_letters": "the artist's names' letters", "origin": "the artist's origin", "guess": "guessed", "vowels": "vowels guessed"}
_SURE = ("alphabet", "language", "artist_songs", "letters", "artist_letters")


def _sure(candidate: LatinCandidate) -> bool:
    """Ticked at first, and taken by the rule."""
    return (candidate.basis or ("", ""))[1] in _SURE


def _describe(candidate: LatinCandidate) -> str:
    system, settled_by = candidate.basis or ("", "")
    how = f"{system}, {_SETTLED_BY[settled_by]}" if _SETTLED_BY.get(settled_by) else system
    return f"{candidate.name}  ->  {candidate.suggestion}   [{how}]   ({candidate.kind}, {candidate.context})"


def _facts(candidate: LatinCandidate) -> dict:
    system, settled_by = candidate.basis or (None, None)
    return {"kind": candidate.kind, "system": system, "settled_by": settled_by}


def _question(candidate: LatinCandidate) -> Question:
    """The question about a name's Latin form left for the owner (done_checks.ask_later())."""
    return Question("latin_forms", [candidate.row.id], f"{candidate.name}  ({candidate.kind}, {candidate.context})",
                    "Its Latin form?", candidate.kind, saves="latin", typed=True, facts=_facts(candidate),
                    proposals=[(_describe(candidate), candidate.suggestion)] if candidate.suggestion else [])


def _pick_kinds(session) -> tuple | None:
    """The kinds ticked; () when nothing lacks a Latin form, None when the
    user cancelled or ticked none."""
    counts = {kind: len(missing_latin_forms(session, (kind,))) for kind in _KIND_LABELS}
    if not any(counts.values()):
        return ()
    if unattended_now():
        return tuple(_KIND_LABELS)
    choices = [questionary.Choice(f"{label} ({counts[kind]} without one)", value=kind, checked=bool(counts[kind]))
               for kind, label in _KIND_LABELS.items()]
    picked = questionary.checkbox("Which names do you want to go through?", choices=choices).ask()
    return tuple(picked) if picked else None


def _accept_suggestions(candidates: list[LatinCandidate]) -> set:
    """One checkbox list of the suggestions; returns the indexes settled -
    saved, or left unticked and remembered as having no Latin form (a
    stylised name: "✻H+3+ЯД✻7luCJIo0T6...")."""
    offered = [i for i, c in enumerate(candidates) if c.suggestion]
    if not offered:
        return set()
    review_header(f"{len(offered)} name(s) have a suggested Latin form. Tick the ones to save",
                  "(space toggles, a toggles all, i inverts, enter confirms). Ticked: those the alphabet, the "
                  "song's language or the letters settle. The rest can be typed next.")
    selected = tick_items("Save these Latin forms:", offered, lambda i: _describe(candidates[i]),
                          checked=lambda i: _sure(candidates[i]),
                          rule="latin_forms", facts=lambda i: _facts(candidates[i]))
    if selected is None:
        return set()
    for i in selected:
        set_latin_form(candidates[i].row, candidates[i].suggestion)
    unticked = [i for i in offered if i not in selected]
    if unticked and ask_yes_no(f"Remember the {len(unticked)} unticked name(s) as having no Latin form "
                               f"(not asked again)?"):
        session = object_session(candidates[unticked[0]].row)
        for kind in _KIND_LABELS:
            mark_done("latin_forms", [candidates[i].row.id for i in unticked if candidates[i].kind == kind],
                      kind, session)
    else:
        unticked = []
    submit_global_database_session()
    if selected:
        show(f"Saved {len(selected)} Latin form(s).")
    return set(selected) | set(unticked)


def _type_the_rest(candidates: list[LatinCandidate]) -> tuple[int, list]:
    """One by one, each saved as soon as it's typed. Returns how many, and
    the candidates typed; those left empty or not reached (Ctrl+C) wait in
    the pending questions."""
    show("Type each Latin form (the suggestion, if any, is filled in). "
          "Leave it empty to answer it later (Pending questions), Ctrl+C to stop.")
    answered = []

    def save(candidate, typed):
        set_latin_form(candidate.row, typed)
        submit_global_database_session()
        answered.append(candidate)

    saved = type_each(candidates, lambda c: f"[yellow]{escape(c.name)}[/yellow]  "
                                            f"[dim]({c.kind}, {escape(c.context)})[/dim]",
                      "Latin form:", save, default=lambda c: c.suggestion or "", later=_question)
    return saved, answered


def fill_latin_forms() -> None:
    session, _ = open_and_set_global_database_sessions()
    kinds = _pick_kinds(session)
    if kinds is None:
        show("Nothing picked.")
        return
    # Not the names the owner went through already (checks.db)
    done = {kind: done_ids("latin_forms", kind, session) for kind in _KIND_LABELS}
    candidates = [c for c in (missing_latin_forms(session, kinds) if kinds else []) if c.row.id not in done[c.kind]]
    if not candidates:
        show("Every name in another alphabet already has a Latin form.")
        return

    accepted = _accept_suggestions(candidates)
    rest = [c for i, c in enumerate(candidates) if i not in accepted]
    if not rest:
        return
    without = sum(1 for c in rest if not c.suggestion)
    if not ask_yes_no(f"Go through the other {len(rest)} one by one ({without} without a suggestion)?",
                      later=[_question(c) for c in rest]):
        submit_global_database_session()  # the questions left for later are saved at the commit
        return
    saved, answered = _type_the_rest(rest)
    for kind in _KIND_LABELS:
        mark_done("latin_forms", [c.row.id for c in answered if c.kind == kind], kind, session)
    submit_global_database_session()
    show(f"Saved {saved} Latin form(s).")


def edit_latin_form(obj) -> None:
    """Set or clear one Song / Artist / Album's Latin form from an editor.
    Caller shows the row; this asks and commits."""
    name, current = name_of(obj), latin_of(obj)
    start = current or suggest_latin_for(obj) or ""
    typed = questionary.text(f'Latin form of "{name}" (empty = none):', default=start).ask()
    if typed is None:
        show("Aborted")
        return
    old = set_latin_form(obj, typed)
    submit_global_database_session()
    show(f'Latin form of "{escape(name)}": {escape(old or "---")} --> {escape(latin_of(obj) or "---")}')
