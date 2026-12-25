"""How MDHS fetches requests from a MusicDatabaseWired on another machine
(ADR-0006, "First public use"): the words both ends use. MDHS runs one of the
commands over ssh, with a key that can run nothing else there
(wired/musicdatabase_wired/handover.py), and gets one JSON object back.

    waiting  -> {"format", "waiting": <how many>}
    take     -> {"format", "waiting", "requests": [{"name", "sha256", "data" (base64)}, ...]}
    done     <- {"done": [{"name", "sha256"}, ...]} on its input
             -> {"format", "done": [<the names that are out of the way now>]}

`take` changes nothing: a request is offered again until `done` names it, which
MDHS sends only once the file is safe in its own inbox."""

FORMAT = 1
WAITING, TAKE, DONE = "waiting", "take", "done"
COMMANDS = (WAITING, TAKE, DONE)
# One `take`, so neither end holds much in memory; more are fetched in turns
MAX_FILES = 200
MAX_BATCH_BYTES = 8 * 1024 * 1024
# base64 takes a third more, plus the names and one file over the limit above
MAX_ANSWER_BYTES = 16 * 1024 * 1024
MAX_DONE_BYTES = 256 * 1024
