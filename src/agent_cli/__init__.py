"""mdcli: MusicDatabase's commands for an AI agent or a script - what the
menus do, without the menus (mdcli.py / mdcli.sh at the repo root).

A sibling of src/menu/ (ADR-0001): every command calls the same functions
the menus call, so an answer here does what the same answer there does.
JSON on stdout, the messages those functions print on stderr. Commands
that write hold the automation's lock (app_lock.try_exclusive_lock()), so
they refuse while the app is open and never run alongside the automatic
pass. Questions the menus would ask on the way are answered from the
caller's answers file or by the unattended default
(utils/ui/prompts.scripted()) and listed in the output, never waited for.
Reference: docs/runbooks/agent-cli.md."""
