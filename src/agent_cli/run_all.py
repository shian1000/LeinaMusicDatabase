"""mdcli run-all: Manage database -> "Run all clean-ups and lookups in
order" without the menu - RUN_ALL_STEPS in RUN_ALL_STEP_LABELS' order, each
step's questions answered from an answers file's "followups" or by the
unattended defaults (prompts.scripted(), as `requests answer`), every
question reached logged per step. Run it once without answers to see what
the steps ask, then again with followups for the lists to take."""

import time

from agent_cli.context import CliError, database, nobody_asked


def run_all(steps: str | None = None, answers_file: str | None = None) -> dict:
    """`steps`: comma-separated keys of constants.RUN_ALL_STEP_LABELS (in
    that order whatever the order given); default the steps on in Settings
    -> "Run all: steps". A step that fails is rolled back and reported; the
    rest still run."""
    from config.constants import RUN_ALL_STEP_LABELS
    from utils.common import decision_log
    from utils.common.run_all_settings import steps_turned_off
    from menu.main_menu.enter_database.manage_database import RUN_ALL_STEPS, _undo_unsaved_changes

    if steps:
        wanted = [key.strip() for key in steps.split(",") if key.strip()]
        unknown = [key for key in wanted if key not in RUN_ALL_STEP_LABELS]
        if unknown:
            raise CliError(f"unknown step(s): {', '.join(unknown)}", code="bad_arguments",
                           steps=list(RUN_ALL_STEP_LABELS))
        keys = [key for key in RUN_ALL_STEP_LABELS if key in wanted]
    else:
        turned_off = steps_turned_off()
        keys = [key for key in RUN_ALL_STEP_LABELS if key not in turned_off]
    followups = None
    if answers_file:
        from agent_cli.request_review import read_answers
        followups = read_answers(answers_file).get("followups")
    results = []
    with database(write=True), nobody_asked(followups) as script:
        for key in keys:
            label = RUN_ALL_STEP_LABELS[key]
            asked, taken, started = len(script.log), len(script.taken), time.monotonic()
            status, error = "done", None
            try:
                with decision_log.step(label):
                    RUN_ALL_STEPS[key]()
            except Exception as exc:  # the step's unsaved part undone, the rest go on
                _undo_unsaved_changes()
                status, error = "failed", f"{type(exc).__name__}: {exc}"
            results.append({"step": key, "label": label, "status": status,
                            "seconds": round(time.monotonic() - started, 1),
                            **({"error": error} if error else {}),
                            "questions": script.log[asked:],
                            "taken_by_rules": [item for _, item in script.taken[taken:]]})
    return {"steps": results,
            "unanswered": sum(1 for r in results for q in r["questions"] if q.get("source", "").startswith("default"))}
