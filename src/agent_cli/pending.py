"""mdcli pending: Manage database -> "Pending questions" without the menu -
the questions the steps left for the owner (done_checks.ask_later()),
listed, and answered from a file through the menu's own
pending_review.apply_answer()."""

import json
from pathlib import Path

from agent_cli.context import CliError, database


def _question_json(question) -> dict:
    from utils.ui.pending_review import SAVES, step_label

    return {"id": question.id, "step": question.step, "step_label": step_label(question.step),
            "kind": question.kind, "ids": question.ids, "label": question.label, "question": question.question,
            "proposals": [{"label": label, "value": value} for label, value in question.proposals],
            "typed": question.typed and question.saves in SAVES, "saves": question.saves,
            "answers": (["pick", "value"] if question.saves in SAVES else []) + ["dismiss", "again"],
            "facts": question.facts, "asked_at": question.asked_at}


def list_questions() -> dict:
    """Every question still open (one whose value was filled in since, or
    whose items are gone, left out), oldest first."""
    from utils.ui.pending_review import open_questions

    with database(write=False) as session:
        questions = open_questions(session, settle_stale=False)
        return {"count": len(questions), "questions": [_question_json(q) for q in questions]}


def _read(path: str) -> list:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CliError(f"{path}: can't be read ({exc})", code="bad_answers_file") from exc
    answers = data.get("answers") if isinstance(data, dict) else data
    if not isinstance(answers, list) or not all(isinstance(a, dict) and "id" in a and "answer" in a
                                                for a in answers):
        raise CliError(f'{path}: not an answers file (a list of {{"id": ..., "answer": ...}})',
                       code="bad_answers_file")
    return answers


def _resolve(question, given) -> tuple[str, object]:
    """(answer, value) for apply_answer(): "dismiss", "again", {"pick": a
    proposal's position or a piece of its label}, {"value": what to save}."""
    from utils.ui.pending_review import AGAIN, DISMISS

    if given in (DISMISS, AGAIN):
        return given, None
    if isinstance(given, dict) and "value" in given:
        return "save", given["value"]
    if isinstance(given, dict) and "pick" in given:
        wanted, labels = given["pick"], [label for label, _ in question.proposals]
        position = (wanted if isinstance(wanted, int) and not isinstance(wanted, bool) and 0 <= wanted < len(labels)
                    else next((i for i, label in enumerate(labels)
                               if isinstance(wanted, str) and wanted.casefold() in label.casefold()), None))
        if position is None:
            raise CliError(f"question {question.id}: no proposal {wanted!r}", code="bad_answer",
                           proposals=labels)
        return "save", question.proposals[position][1]
    raise CliError(f"question {question.id}: {given!r} isn't dismiss / again / {{\"pick\": ...}} / "
                   f"{{\"value\": ...}}", code="bad_answer")


def answer(path: str) -> dict:
    """Apply an answers file, every answer checked before anything is saved;
    a value that can't be saved stops the command with nothing saved."""
    from utils.ui.pending_review import apply_answer, open_questions

    answers = _read(path)
    with database(write=True) as session:
        questions = {q.id: q for q in open_questions(session)}
        planned = []
        for given in answers:
            question = questions.get(given["id"])
            if question is None:
                raise CliError(f"no open question {given['id']!r} (pending list shows them)", code="bad_answer")
            planned.append((question, *_resolve(question, given["answer"])))
        results = []
        for question, what, value in planned:
            try:
                done = apply_answer(session, question, what, value)
            except ValueError as exc:
                raise CliError(str(exc), code="bad_answer") from exc
            results.append({"id": question.id, "label": question.label, "done": done})
        return {"answered": results, "left": len(questions) - len(results)}


def apply_rules() -> dict:
    """The questions a rule takes by now (pending_review.apply_rules()),
    answered and saved: the owner's rules on their facts, a genre the
    album's / artist's other songs share by now."""
    from utils.ui.pending_review import apply_rules as answer_by_rules, count_pending

    with database(write=True) as session:
        taken = answer_by_rules(session)
        answered = [{"id": question.id, "label": question.label, "value": value, "rule": rule, "by": owner}
                    for question, value, rule, owner, _ in taken]
    return {"answered": answered, "left": count_pending()}  # after the commit
