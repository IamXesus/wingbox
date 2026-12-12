"""Command-line entry point for Wingbox.

    wingbox init [PATH] [--force] [--sexp] [--language L --style S --yes --scaffold]
                                            Detect the parts of a repository and the architecture style of each,
                                            print the candidates and write .wingbox/config.yaml (kept if present
                                            unless --force) and .wingbox/assistant-setup.md (lines a team may
                                            add by hand); then wingbox learn settles the open points
    wingbox init --from-folders PART [--force] [--sexp]
                                            For a part no style fits ("." is the repository): write its layers
                                            into .wingbox/config.yaml from the order of its folders in the graph
    wingbox advice [--learned]              The open recommendations (or what was learned from past ones);
    wingbox advice accept|reject <id> [--reason TEXT]   record the decision in .wingbox/decisions.sexp
    wingbox align [PART] [--to STYLE] [--learn]
                                            Architecture gaps of each part against its style (or another one);
                                            --learn writes learned folders to .wingbox/config.yaml and the rest
                                            to .wingbox/baseline.sexp
    wingbox place "<what>" [--part PART]    The layer and folder for new code, by the placement rules of the style
    wingbox compare                         The parts of a monorepo side by side per language: styles, layers,
                                            differences, and advice for a part that deviates from the majority
    wingbox learn [PART] [--agent|--human] [--sexp] [--again] [--yes]
                                            A coding agent gets a task: read the folders the style cannot place and
                                            answer in a fixed format; a person gets the deterministic learning to confirm
    wingbox learn --apply [FILE]            Validate the agent's answer (stdin or FILE) and record it in .wingbox/
    wingbox build [PATH] [build options]    Build the code graph of a project (default: current directory)
                                            into PATH/.wingbox/: index.sexp, REPORT.md and map.html
    wingbox open [PATH]                     Open .wingbox/map.html of the project in the browser
    wingbox <command> [arguments] [--human|--json]
                                            Query the code graph: impact, usages, quick, analyze, search, ...
                                            `wingbox impact a.py b.py 2` answers for several files at once
    wingbox infra [arguments]               Build the infrastructure topology (Kustomize, Helm, Terraform)
    wingbox install [--assistant NAME ...] [--without ITEM,...] [--global-gitignore] [--yes] [--dry-run] [--sexp]
                                            Set up your assistants in your own settings: the skill, an
                                            always-on block, the Claude Code hooks; in a terminal shows the
                                            list to untick; items: skill, block, search-hook, edit-hook,
                                            session-hook, git-hook (or ASSISTANT:ITEM; --without none: all)
    wingbox uninstall [--global|--project] [--assistant NAME ...] [--without ITEM,...] [--sexp]
                                            Remove the installed assistant files and hooks (except --without items);
                                            --project: what versions before 0.9.0 wrote into a repository
    wingbox update [--check] [--dry-run] [--sexp]
                                            Upgrade with the installer that installed Wingbox (pipx, uv
                                            or pip), then refresh what install put in place
    wingbox add [LANGUAGE ...] [--list]     Kept for compatibility with 0.12: every parser is in the package
    wingbox arch init [--root DIR] [--ratchet] [--policy closed|open] [--force] [--dry-run] [--format human|sexp|json]
                                            Infer formal `arch:` rules from the graph and grandfather legacy debt into
                                            .wingbox/baseline.sexp (ratchet mode)
    wingbox arch check [--root DIR] [--files PATH ...] [--diff [REF]] [--strict] [--format sexp|json|human]
                                            Evaluate formal architecture rules (allow/forbid/layers/public_exports/acyclic/required)
    wingbox arch ratchet [--root DIR] [--shrink]
                                            Remove resolved stale entries from .wingbox/baseline.sexp
    wingbox hook pre-search                 The Claude Code PreToolUse hook (reads the hook input on stdin)
    wingbox hook dirty                      The Claude Code PostToolUse hook on Edit and Write: marks the
                                            changed file so the graph is refreshed before its next use
    wingbox hook session-start              The SessionStart hook: refreshes a stale graph in the background
    wingbox hook git                        The PostToolUse hook on Bash: after git switch, checkout, pull,
                                            merge, rebase, reset or stash pop, refreshes in the background
    wingbox mcp [--root DIR]                Run the MCP server on stdio for an MCP client (default: current directory)
    wingbox mcp --http [--host A] [--port N]  The same server over HTTP, for an agent on another machine (pip install "wingbox[http]")
    wingbox --version

Assistants: claude-code, codex, gemini, cursor, copilot, agents (the shared
~/.agents/skills folder). Without --assistant, install uses those whose
configuration folder exists in the home folder. Project setup also updates
.gitignore. Select Global Git ignore or pass --global-gitignore to add
.wingbox/ to Git's global excludes file.

`wingbox build` runs scripts/build_code_graph.py and every query command runs
scripts/code_graph_search.py, so the options and the output are the ones
documented for those scripts. Relative values of --root and --map are resolved
against the current directory.

The commands that answer a question (the query commands, advice, align, place
and compare) print S-expressions by default: the compact form agents read,
never cut. --human prints the text for people (its long lists stop at a limit
unless --all) and --json prints the same answer as one JSON object for code.
--sexp is still taken by the commands that had it and prints what version 0.13
printed with it (for impact and usages: one flat fact per line), so a script
written for that version reads what it read. The commands that set something
up for a person (init, learn, install, uninstall, update, build, open) print
text and keep their own options.

Everything Wingbox writes into a project lives in .wingbox/, which also marks
the project: a command finds the nearest folder at or above the current one
(or --root) that holds .wingbox/index.sexp. The code graph (.wingbox/index.sexp)
is the file agents query. REPORT.md and map.html say the same thing to a
person: the report in text, the map as an interactive page that opens in a
browser without a network connection. .wingbox/.gitignore keeps the generated
files out of git, itself included; the whole folder can be ignored as well.

.wingbox/config.yaml states the architecture style of each part of the
repository; `wingbox build` reads it when present. It, decisions.sexp,
learned.sexp and baseline.sexp are written by people or agents and stay
visible to git.

Query commands, the MCP tools and the search hook bring the graph up to date
before they read it: the files changed since the last build (marked by the
hooks, or found by comparing sizes and times with the last build's snapshot)
are patched in, or an incremental build runs. WINGBOX_AUTO_REFRESH=0 turns
this off; a stale graph is then reported as such.
"""
from __future__ import annotations

import os
import shutil
import sys
from dataclasses import dataclass, replace
from datetime import date
from importlib import import_module
from pathlib import Path
from types import ModuleType
from typing import Optional

from wingbox.launch import module_command, without_starting_folder

_PATH_OPTIONS = ("--root", "--map")
_VALUE_OPTIONS = _PATH_OPTIONS + ("--lsp-timeout", "--exclude-dir")
_PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))
BUILD_USAGE = """usage: wingbox build [PATH] [--full] [--exclude-dir NAME ...] [--lsp] [--lsp-timeout SECONDS]

Build the code graph of the project at PATH (default: the current folder).
Everything goes into PATH/.wingbox/: index.sexp (the graph agents query),
REPORT.md and map.html (for people; `wingbox open` shows the map), the build
cache and what keeps the graph fresh. A later build parses only the files
whose content changed.

  --full                 Parse every file again instead of reusing the cache
  --exclude-dir NAME     Skip every folder with this name (repeatable)
  --lsp                  Add the edges a language server finds (slower)
  --lsp-timeout SECONDS  Time limit of one language-server request (default 15)"""


@dataclass(frozen=True)
class OutputsWritten:
    report: str
    page: str


@dataclass(frozen=True)
class OutputsFailed:
    error: str


OutputsResult = OutputsWritten | OutputsFailed


def absolutize_path_options(args: list[str], cwd: str) -> list[str]:
    """Resolve relative --root and --map values against cwd."""
    resolved: list[str] = []
    index = 0
    while index < len(args):
        argument = args[index]
        resolved.append(argument)
        if argument in _PATH_OPTIONS and index + 1 < len(args):
            resolved.append(os.path.normpath(os.path.join(cwd, args[index + 1])))
            index += 2
            continue
        index += 1
    return resolved


def build_arguments(args: list[str], cwd: str) -> list[str]:
    """Arguments of `wingbox build` for the builder: PATH (default cwd) becomes --root."""
    options: list[str] = []
    positional: list[str] = []
    index = 0
    while index < len(args):
        argument = args[index]
        if argument in _VALUE_OPTIONS and index + 1 < len(args):
            options.extend([argument, args[index + 1]])
            index += 2
            continue
        (options if argument.startswith("-") else positional).append(argument)
        index += 1
    if "--root" not in options:
        options = ["--root", positional[0] if positional else "."] + options
        positional = positional[1:]
    return absolutize_path_options(options + positional, cwd)


def scripts_directory(package_dir: str) -> str:
    """Directory of the bundled scripts: inside the installed package, or scripts/ in a checkout."""
    bundled = os.path.join(package_dir, "_scripts")
    if os.path.isdir(bundled):
        return bundled
    return os.path.normpath(os.path.join(package_dir, os.pardir, os.pardir, "scripts"))


def skill_directory(package_dir: str) -> str:
    """Directory of the packaged skill (SKILL.md, references/): inside the package, or the checkout root."""
    bundled = os.path.join(package_dir, "_skill")
    if os.path.isdir(bundled):
        return bundled
    return os.path.normpath(os.path.join(package_dir, os.pardir, os.pardir))


def read_skill_files(directory: str) -> dict[str, bytes]:
    """SKILL.md and references/*.md, keyed by their path inside the skill folder."""
    files: dict[str, bytes] = {}
    names = ["SKILL.md"] + sorted(
        "references/" + name
        for name in os.listdir(os.path.join(directory, "references"))
        if name.endswith(".md")
    )
    for name in names:
        with open(os.path.join(directory, name), "rb") as handle:
            files[name] = handle.read()
    return files


def global_hook_program(argv0: str, python: str) -> tuple[str, ...]:
    """The program of the hooks of a global install: the absolute `wingbox` program, else this Python."""
    name = os.path.basename(argv0).lower()
    program = os.path.abspath(argv0) if name in ("wingbox", "wingbox.exe") and os.path.isfile(argv0) else None
    program = program or shutil.which("wingbox")
    return (program,) if program else module_command(python, "wingbox.cli")


def _platform() -> ModuleType:
    """scripts/portable.py, imported directly: the stream set-up runs before any command."""
    directory = scripts_directory(_PACKAGE_DIR)
    if directory not in sys.path:
        sys.path.insert(0, directory)
    return import_module("portable")


def load_script(name: str) -> ModuleType:
    directory = scripts_directory(_PACKAGE_DIR)
    if directory not in sys.path:
        sys.path.insert(0, directory)
    return import_module(name)


def _version() -> str:
    # Imported here: importlib.metadata costs more than the whole search hook needs.
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("wingbox")
    except PackageNotFoundError:
        return "0+unknown"


def _store(root: str) -> tuple[str, str]:
    """(path of .wingbox/decisions.sexp, its text or "")."""
    load_script("architecture")
    from architecture.decisions import STORE_FILE

    path = os.path.join(root, STORE_FILE)
    try:
        # A byte that is not UTF-8 (a reason typed in another encoding) never stops a build: the line is
        # read with the replacement character in its place.
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            return path, handle.read()
    except FileNotFoundError:
        return path, ""


def _prepare_wingbox(root: str) -> None:
    """Create ROOT/.wingbox/ with the .gitignore of the builder (it leaves the files people decide on visible)."""
    load_script("build_code_graph").prepare_wingbox_directory(root)


def _append(path: str, lines: list[str]) -> Optional[str]:
    if not lines:
        return None
    try:
        _prepare_wingbox(os.path.dirname(os.path.dirname(path)))
        with _platform().open_unlinked(path, "a", encoding="utf-8", newline="\n") as handle:
            handle.write("\n".join(lines) + "\n")
    except OSError as error:
        return f"cannot write {path}: {error}"
    return None


def _learned_removed_by_config(root: str, store, today: str) -> list[str]:
    """`learned-layer` folders that .wingbox/config.yaml does not list: the config undid them."""
    from architecture.config import ConfigOk, read_config
    from architecture.library import load_library
    from architecture.repository import text_reader
    from architecture.sexp import q

    if not store.learned:
        return []
    config = read_config(text_reader(root), load_library())
    if not isinstance(config, ConfigOk):
        return []
    listed = {(part.path, folder) for part in config.parts for _layer, folders in part.layers for folder in folders}
    return [
        f"(learned-removed {q(item.part)} {q(item.folder)} :by config :at {today})"
        for item in store.learned if (item.part, item.folder) not in listed
    ]


def record_decisions(root: str, graph_path: str, advice: tuple) -> list | str:
    """Log the advice of this build and the outcome of the open advice in .wingbox/decisions.sexp;
    return the advice still worth showing, best first (or an error)."""
    import hashlib

    builder = load_script("build_code_graph")
    from architecture.decisions import read_store, reconcile, visible
    from architecture.repository import list_files

    path, text = _store(root)
    with open(graph_path, "rb") as handle:
        graph_hash = hashlib.sha256(handle.read()).hexdigest()[:12]
    paths = list_files(root, frozenset(builder.SKIP_DIRS), frozenset())
    store = read_store(text)
    lines = reconcile(store, advice, paths, date.today().isoformat(), graph_hash)
    lines += _learned_removed_by_config(root, store, date.today().isoformat())
    # The log is a file to commit: a build starts it only in a project set up with init, learn, align --learn
    # or advice (it holds config.yaml or the log already), so a plain build leaves `git status` clean.
    if os.path.exists(path) or os.path.exists(os.path.join(root, ".wingbox", "config.yaml")):
        error = _append(path, lines)
        if error:
            return error
    return visible(read_store(text + "\n".join(lines)), advice)


def _warn_skipped(file: str, problems: list[str]) -> None:
    """One warning per line of a file of .wingbox/ that was not read: the command goes on without it."""
    for problem in problems:
        print(f"[wingbox] WARNING: {file} {problem}: the line is skipped", file=sys.stderr)


def _with_kept_keys(root: str, rendered: str) -> str:
    """The rendered parts with the other keys of the present ROOT/.wingbox/config.yaml (`generators:`) after
    them: a command that writes the parts anew replaces the parts and nothing else of the file."""
    from architecture.config import CONFIG_FILE, kept_keys
    from architecture.repository import read_text_file

    existing = read_text_file(root, CONFIG_FILE)
    return rendered + (kept_keys(existing) if isinstance(existing, str) else "")


def _config_refused(text: str, library) -> Optional[str]:
    """Why a text is not written as .wingbox/config.yaml: the check that reads the file refuses it. Every
    writer of the file asks this before it replaces the file, so that the next build can read it."""
    from architecture.config import CONFIG_FILE, refused_config

    refused = refused_config(text, library)
    if refused is None:
        return None
    return f"{CONFIG_FILE} not written: the check of the file refuses what Wingbox was about to write ({refused})"


def _advice_command(args: list[str], cwd: str) -> int:
    """`wingbox advice [--learned] [--human]`, `wingbox advice accept|reject <id> [--reason TEXT]`."""
    load_script("architecture")
    from architecture.advice import to_sexp
    from architecture.decisions import STORE_FILE, needs_reason, read_store, user_outcome, visible
    from architecture.sexp import q

    root = _find_root(cwd)
    if root is None:
        _no_project(cwd)
        return 1
    path, text = _store(root)
    store = read_store(text)
    _warn_skipped(STORE_FILE, store.skipped)
    if args and args[0] in ("accept", "reject"):
        if len(args) < 2:
            print(f"[wingbox] ERROR: wingbox advice {args[0]} <id> [--reason TEXT]", file=sys.stderr)
            return 2
        reason = args[args.index("--reason") + 1] if "--reason" in args and args.index("--reason") + 1 < len(args) else ""
        if args[0] == "reject" and not reason.strip() and needs_reason(store, args[1]):
            # The finding stays in `boundaries`; its advice leaves the list only with the reason on record.
            print(f"[wingbox] ERROR: advice {args[1]} is about a rule break: reject it with a reason, "
                  f"wingbox advice reject {args[1]} --reason TEXT", file=sys.stderr)
            return 2
        line = user_outcome(store, args[1], args[0] == "accept", reason, date.today().isoformat())
        if line is None:
            print(f"[wingbox] ERROR: no advice with id {args[1]} in {path}", file=sys.stderr)
            return 1
        error = _append(path, [line])
        if error:
            print(f"[wingbox] ERROR: {error}", file=sys.stderr)
            return 1
        print(line)
        return 0
    sexp = "--human" not in args
    if "--learned" in args:
        for item in store.learned:
            fact = f"(learned-layer {q(item.part)} {q(item.folder)} {item.layer} :from {item.source})"
            print(fact if sexp else f"{item.part}: folder {item.folder}/ is {item.layer} (learned from {item.source})")
        if not store.learned:
            print("(learned-none)" if sexp else "Nothing learned yet.")
        return 0
    search = load_script("code_graph_search")
    graph = search.CodeGraph()
    loaded = graph.load(_graph_file(root), root)
    if isinstance(loaded, search.MapLoadErr):
        print(f"[wingbox] ERROR: {loaded.error}", file=sys.stderr)
        return 1
    advice, quiet = search.advice_items(graph)
    for item in visible(store, advice):
        print(to_sexp(item) if sexp else f"{item.id}  {item.kind}  {item.target}\n  {item.reason} [{item.style}: {item.rule}]")
    if sexp:
        for part, why in quiet:
            print(f"(advice-none {q(part)} :reason {q(why)})")
    elif quiet:
        unchecked = [(part, why) for part, why in quiet if why.startswith("not checked: ")]
        for part, why in unchecked:
            print(f"not checked: part {part} - {why[len('not checked: '):]}")
        others = [part for part, why in quiet if not why.startswith("not checked: ")]
        if others:
            print(f"no advice for {len(others)} parts without a determined style: {', '.join(others)}")
    return 0


def _find_root(cwd: str) -> Optional[str]:
    """The project at or above cwd: the nearest folder whose .wingbox/ holds the graph."""
    from wingbox import freshness

    return freshness.find_project(cwd)


def _no_project(cwd: str) -> None:
    from wingbox import freshness

    print(f"[wingbox] ERROR: {freshness.no_project_message(cwd)}", file=sys.stderr)


def _graph_file(root: str) -> str:
    """The code graph of the project at root (.wingbox/index.sexp)."""
    from wingbox import freshness

    return freshness.graph_path(root)


def _atom(text: str) -> str:
    import re

    load_script("architecture")
    from architecture.sexp import q

    return text if re.fullmatch(r"[A-Za-z0-9_./@+-]+", text) else q(text)


def _align_command(args: list[str], cwd: str) -> int:
    """`wingbox align [PART] [--to STYLE] [--learn] [--human]`: gaps, migration view, learning."""
    import dataclasses

    load_script("architecture")
    from architecture import align
    from architecture.advice import PartRules
    from architecture.config import CONFIG_FILE, render_config
    from architecture.baseline import terms_sexp
    from architecture.facts import BASELINE_FILE
    from architecture.library import load_library
    from architecture.plan import LayerFolder, RepositoryPlan
    from architecture.sexp import q
    from architecture.words import normalise

    sexp, learn = "--human" not in args, "--learn" in args
    # Facts asked for by name (--sexp, --json) are never the questionnaire.
    if learn and "--to" not in args and "--sexp" not in args and "--json" not in args:
        from architecture import agent_learn

        if agent_learn.learn_mode(tuple(args), os.environ, sys.stdin.isatty(), sys.stdout.isatty()).mode == "human":
            # A person at a terminal: the questionnaire of `wingbox learn` (an agent gets the task there).
            return _learn_command(["--human", *[a for a in args if a != "--learn"]], cwd)
    to_style = args[args.index("--to") + 1] if "--to" in args and args.index("--to") + 1 < len(args) else ""
    rest = [a for i, a in enumerate(args) if not a.startswith("--") and (i == 0 or args[i - 1] != "--to")]
    root = _find_root(cwd)
    if root is None:
        _no_project(cwd)
        return 1
    search = load_script("code_graph_search")
    graph = search.CodeGraph()
    loaded = graph.load(_graph_file(root), root)
    if isinstance(loaded, search.MapLoadErr):
        print(f"[wingbox] ERROR: {loaded.error}", file=sys.stderr)
        return 1
    library = load_library()
    target = library.style(to_style) if to_style else None
    if to_style and target is None:
        print(f"[wingbox] ERROR: unknown style {to_style}", file=sys.stderr)
        return 2
    parts, modules, _dependents, dependencies = search.architecture_inputs(graph)
    project_baseline = {pair: file for pair, file in graph.known.items() if file != BASELINE_FILE}
    type_only = frozenset(
        (source, target) for source, targets in dependencies.items() for target in targets
        if search.is_type_only_import(graph, source, target)
    )
    facts: list[str] = []
    learned_layers: dict[str, list] = {}
    baseline_lines: list[str] = []
    bases: dict[str, object] = {}
    learn_context = _learn_context(root, library) if learn and target is None else None
    # The owner, reason and end date a person wrote on an entry stay on it when the baseline is written again.
    kept_terms = _baseline_terms(root) if learn and target is None else {}

    def kept(*key: str) -> str:
        return terms_sexp(kept_terms[key]) if key in kept_terms else ""

    for part in parts:
        if rest and part.path not in rest:
            continue
        if not part.denies:
            facts.append(f"(align-none {q(part.path)} :reason {q(f'style {part.style} ({part.state}): no rules to align with')})")
            continue
        rules, mapping, layers = part, None, tuple(sorted(part.ranks, key=lambda l: (-part.ranks[l], l)))
        label = f":style {part.style}"
        if target is not None:
            mapping = target.mapping_from(part.style)
            if mapping is None:
                facts.append(f"(align-none {q(part.path)} :reason {q(f'no mapping from {part.style} to {target.id}')})")
                continue
            rules = PartRules(part.path, target.id, part.state, {l.id: l.rank for l in target.layers},
                              {(d.source, d.target): (d.reason, d.severity, d.fix) for d in target.denies})
            layers = tuple(l.id for l in target.layers)
            label = f":style {target.id} :from {part.style}"
        result = align.align_part(rules, modules, dependencies, layers, mapping, type_only)
        facts.append(
            f"(align-part {q(part.path)} {label} :placed {result.placed} :files {result.files} "
            f":following {result.following} :dependencies {result.dependencies} "
            f":present {q(' '.join(result.layers_present))} :missing {q(' '.join(result.layers_missing))})"
        )
        for gap in result.gaps:
            example = f" :example {q(gap.example)}" if gap.example else ""
            facts.append(f"(align-gap {q(part.path)} :kind {gap.kind} :target {q(gap.target)} :count {gap.count}{example})")
        if not learn or target is not None:
            continue
        if part.style == "declared":
            facts.append(f"(align-learned-none {q(part.path)} :reason {q('declared rules: nothing is guessed, the baseline comes from them')})")
            learned = ()
        else:
            learned = _learn_part(part, library, modules, dependencies, learn_context, facts, bases)
            learned_layers[part.path] = list(learned)
        for entry in align.baseline(part, modules, dependencies, {i.folder: i.layer for i in learned}, project_baseline, type_only):
            baseline_lines.append(
                f"(baseline {q(entry.part)} {_atom(entry.source)} {_atom(entry.target)} :rule {q(entry.rule)} "
                f":from {_atom(entry.origin) if entry.origin == 'align' else q(entry.origin)}"
                f"{kept('baseline', entry.part, entry.source, entry.target)})"
            )
    if learn and target is None:
        # What files do that their layer may not (SQL in a service, ...) is accepted the same way.
        baseline_lines += [
            f"(baseline-capability {q(item.part)} {_atom(item.module)} {item.capability} :line {item.line} :from align"
            f"{kept('baseline-capability', item.part, item.module, item.capability)})"
            for item in search.capability_violations(graph, set(graph.nodes))
            if item.severity == "violation" and (not rest or item.part in rest)
        ]
        error = _write_learned(root, learned_layers, bases, sorted(set(baseline_lines)), facts)
        if error:
            print(f"[wingbox] ERROR: {error}", file=sys.stderr)
            return 1
    print("\n".join(facts) if sexp else _align_text(facts))
    return 0


def _baseline_terms(root: str) -> dict:
    """The terms (owner, reason, end date) stated in .wingbox/baseline.sexp, by entry; {} without the file."""
    from architecture.baseline import read_baseline_terms
    from architecture.facts import BASELINE_FILE

    try:
        with open(os.path.join(root, BASELINE_FILE), "r", encoding="utf-8") as handle:
            return dict(read_baseline_terms(handle.read()))
    except FileNotFoundError:
        return {}


def _align_text(facts: list[str]) -> str:
    """The align facts for people."""
    from architecture.sexp import keyword, parse, positional

    lines: list[str] = []
    for fact in facts:
        t = parse(fact)
        head, part = t[0], (positional(t) or ["."])[0]
        if head == "align-part":
            lines.append(f"{part}  {keyword(t, 'style')}{' (mapped from ' + keyword(t, 'from') + ')' if keyword(t, 'from') else ''}: "
                         f"{keyword(t, 'placed')} of {keyword(t, 'files')} files placed, {keyword(t, 'following')} of "
                         f"{keyword(t, 'dependencies')} dependencies follow the rules"
                         + (f"; missing layers: {keyword(t, 'missing')}" if keyword(t, 'missing') else ""))
        elif head == "align-gap":
            kind, target, count = keyword(t, "kind"), keyword(t, "target"), keyword(t, "count")
            if kind == "rule":
                lines.append(f"  {target}: {count} breaks, e.g. {keyword(t, 'example')}")
            elif kind == "unplaced-folder":
                lines.append(f"  {target}/: {count} files without a layer")
        elif head == "align-style":
            lines.append(f"  closest style: {keyword(t, 'style')} {keyword(t, 'score')} "
                         f"(runner-up {keyword(t, 'runner-up')} {keyword(t, 'runner-up-score')})")
        elif head == "align-placed":
            lines.append(f"  {keyword(t, 'layer')} (by the style): {keyword(t, 'folders')}")
        elif head == "align-learned":
            lines.append(f"  learned: {keyword(t, 'folder')}/ -> {keyword(t, 'layer')} ({keyword(t, 'by')}: {keyword(t, 'why')})")
        elif head in ("align-none", "align-learned-none"):
            lines.append(f"{part}: {keyword(t, 'reason')}")
        elif head == "align-config-written":
            lines.append(f"wrote {t[1]}")
        elif head == "align-baseline":
            lines.append(f"wrote {t[1]} ({keyword(t, 'entries')} known breaks; later builds report only new ones)")
    return "\n".join(lines)


def _learn_context(root: str, library) -> tuple:
    """(plan, parts by path) of the repository, for learning."""
    builder = load_script("build_code_graph")
    from architecture.detect import split_parts
    from architecture.repository import list_files

    skip = frozenset(builder.SKIP_DIRS)
    plan = builder.architecture_plan(root, skip, frozenset())
    if isinstance(plan, builder.Err):
        return None
    paths = list_files(root, skip, frozenset())
    return plan.value, {part.path: part for part in split_parts(paths, library, roots=plan.value.roots)}


def _learn_part(part, library, modules, dependencies, context, facts: list[str], bases: dict) -> tuple:
    """Closest style of the library as the base; the folders it does not place derived by names, patterns
    and imports (architecture/learn.py)."""
    import dataclasses

    from architecture import align
    from architecture.detect import judge
    from architecture.learn import closest_style, derive, unplaced_folders
    from architecture.plan import layer_folders
    from architecture.sexp import q
    from architecture.words import DEFAULT_SETTINGS

    if context is None or part.path not in context[1]:
        return ()
    plan, by_path = context
    files = by_path[part.path]
    current = next((p for p in plan.parts if p.path == part.path), None)
    closest = closest_style(judge(files, library))
    if closest is None or current is None:
        facts.append(f"(align-learned-none {q(part.path)} :reason {q('no style of the library scores on this part')})")
        return ()
    style = library.style(closest.style)
    layers, routing = layer_folders(style, files, DEFAULT_SETTINGS, library)
    base = dataclasses.replace(current, style=style.id, state="configured", layers=layers, routing_root=routing)
    facts.append(
        f"(align-style {q(part.path)} :style {style.id} :score {closest.score:.2f} :coverage {closest.coverage:.2f} "
        f":runner-up {closest.runner_up} :runner-up-score {closest.runner_up_score:.2f})"
    )
    by_layer: dict[str, list[str]] = {}
    for folder in layers:
        by_layer.setdefault(folder.layer, []).append(folder.folder)
    for layer, folders in by_layer.items():
        facts.append(f"(align-placed {q(part.path)} :layer {layer} :folders {q(' '.join(folders))} :by style)")
    by_imports = align.layers_by_imports(part, modules, dependencies)
    derived = [d for d in (derive(folder, members, style, library, by_imports)
                           for folder, members in unplaced_folders(base, files.files, library).items()) if d]
    for item in derived:
        facts.append(f"(align-learned {q(part.path)} :folder {q(item.folder)} :layer {item.layer} :by {item.by} :why {q(item.why)})")
    if derived or style.id != current.style or current.origin != "config":
        bases[part.path] = base
    return tuple(align.Learned(part.path, d.folder, d.layer, f"{d.by}: {d.why}") for d in derived)


def _write_learned(root: str, learned: dict, bases: dict, baseline_lines: list[str], facts: list[str]) -> Optional[str]:
    """Write the base style and the learned folders into .wingbox/config.yaml (with a comment) when
    something changed, the baseline, and the decisions log."""
    import dataclasses

    builder = load_script("build_code_graph")
    from architecture.config import CONFIG_FILE, render_config
    from architecture.facts import BASELINE_FILE
    from architecture.library import load_library
    from architecture.plan import LayerFolder, RepositoryPlan
    from architecture.repository import list_files
    from architecture.sexp import q

    skip = frozenset(builder.SKIP_DIRS)
    plan = builder.architecture_plan(root, skip, frozenset())
    if isinstance(plan, builder.Err):
        return plan.error
    parts = []
    for part in plan.value.parts:
        base = bases.get(part.path, part)
        taught = tuple(LayerFolder(item.folder, item.layer, "learned", f"align: {item.why}", 0) for item in learned.get(part.path, []))
        parts.append(dataclasses.replace(base, layers=taught + tuple(f for f in base.layers if f.match != "learned")))
    library = load_library()
    today = date.today().isoformat()
    text = _with_kept_keys(root, render_config(RepositoryPlan(tuple(parts), plan.value.roots), library, today,
                                               list_files(root, skip, frozenset()))) if bases else ""
    refused = _config_refused(text, library) if bases else None
    if refused:
        return refused
    try:
        _prepare_wingbox(root)
        if bases:   # nothing learned and no style change: the config stays as it is
            with _platform().open_unlinked(os.path.join(root, CONFIG_FILE), "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
            facts.append(f"(align-config-written {q(CONFIG_FILE)})")
        with _platform().open_unlinked(os.path.join(root, BASELINE_FILE), "w", encoding="utf-8", newline="\n") as handle:
            handle.write(f"; written by wingbox align --learn on {today}: rule breaks known at that time\n")
            handle.write('; an entry may state who accepted it, why and until when: :owner "<who>" :reason "<why>" '
                         ":expires YYYY-MM-DD\n")
            handle.write("; (after that day the break is reported as a violation again); align --learn keeps them\n")
            handle.write("\n".join(baseline_lines) + ("\n" if baseline_lines else ""))
    except OSError as error:
        return str(error)
    facts.append(f"(align-baseline {q(BASELINE_FILE)} :entries {len(baseline_lines)})")
    path, _ = _store(root)
    return _append(path, [
        f"(learned-layer {q(part)} {q(item.folder)} {item.layer} :from align :at {today})"
        for part, items in sorted(learned.items()) for item in items
    ])


def _project_folders(start: str, within_repository: bool = False) -> list[str]:
    """The folders a project may be found in, from `start` upward. The walk never reaches the home
    folder, whose .wingbox/ holds the settings of a person, not a project; with `within_repository` it
    ends with the root of the repository (the folder that holds .git)."""
    home = os.path.realpath(str(Path.home()))
    found: list[str] = []
    folder = os.path.abspath(start)
    while os.path.realpath(folder) != home:
        found.append(folder)
        if (within_repository and os.path.exists(os.path.join(folder, ".git"))) or folder == os.path.dirname(folder):
            break
        folder = os.path.dirname(folder)
    return found


def _has_project_config(folder: str) -> bool:
    """True when FOLDER/.wingbox/config.yaml is the config of a project: it has `parts:`. A file that is
    there and cannot be read counts, so that the command reports it."""
    from architecture.config import CONFIG_FILE, declares_parts
    from architecture.declared import NotRead
    from architecture.repository import read_text_file

    text = read_text_file(folder, CONFIG_FILE)
    return isinstance(text, NotRead) or (text is not None and declares_parts(text))


def _place_command(args: list[str], cwd: str) -> int:
    """`wingbox place "<what>" [--part PART] [--human]`: the layer and folder for new code."""
    builder = load_script("build_code_graph")
    from architecture.detect import is_source, is_test_file
    from architecture.library import load_library
    from architecture.place import choose_placement, place_declared
    from architecture.repository import list_files
    from architecture.sexp import q
    from architecture.target import target_layout

    sexp = "--human" not in args
    part_name = args[args.index("--part") + 1] if "--part" in args and args.index("--part") + 1 < len(args) else ""
    words = [a for i, a in enumerate(args) if not a.startswith("--") and (i == 0 or args[i - 1] != "--part")]
    if not words:
        print('[wingbox] ERROR: wingbox place "<what you add>" [--part PART] [--human|--json]', file=sys.stderr)
        return 2
    request = " ".join(words)
    root = next((folder for folder in _project_folders(cwd) if _has_project_config(folder)), _find_root(cwd) or cwd)
    skip = frozenset(builder.SKIP_DIRS)
    plan = builder.architecture_plan(root, skip, frozenset())
    if isinstance(plan, builder.Err):
        print(f"[wingbox] ERROR: {plan.error}", file=sys.stderr)
        return 1
    library = load_library()
    paths = list_files(root, skip, frozenset())
    here = os.path.relpath(cwd, root).replace(os.sep, "/")
    usable = [p for p in plan.value.parts if p.has_rules]
    if part_name:
        usable = [p for p in usable if p.path == part_name]
    else:
        inside = [p for p in usable if p.path == "." or here == p.path or here.startswith(p.path + "/")]
        usable = sorted(inside, key=lambda p: (-len(p.path), p.path)) if inside else sorted(usable, key=lambda p: (-p.files, p.path))
    if not usable:
        return _say(f"(place-none {q(part_name or '.')} :reason {q('no part with rules: a determined style or declared rules')})", sexp)
    part = usable[0]
    prefix = "" if part.path == "." else part.path + "/"
    part_files = [p for p in paths if p.startswith(prefix) and is_source(p) and not is_test_file(p[len(prefix):], library)]

    def examples(folder: str) -> str:
        inside = sorted(p for p in part_files if folder and p.startswith(folder + "/") and "/" not in p[len(folder) + 1:])
        return " ".join(inside[:3])

    if part.style == "declared":
        found = place_declared(part, part_files, request)
        if found is None:
            return _say(f"(place-none {q(part.path)} :reason {q('no folder of the part shares a word with the request')})", sexp)
        folder, layer = found
        return _say(
            f"(place {q(part.path)} :layer {layer} :folder {q(folder)} :present :style declared "
            f":rule {q(part.declared.layers.file + ': layer ' + layer)} :may-import \"not stated\" :examples {q(examples(folder))})",
            sexp,
        )
    style = library.style(part.style)
    choice = choose_placement(style, request)
    if choice is None:
        return _say(f"(place-none {q(part.path)} :reason {q(f'no placement or layer word of {style.id} matches the request')})", sexp)
    items = [i for i in target_layout(part, paths, library) if i.layer == choice.layer and not i.block]
    present = next((i.present[0] for i in items if i.present), "")
    folder = present or (items[0].folder if items else "")
    if folder and part.path != ".":
        folder = f"{part.path}/{folder}"
    exists = bool(folder) and os.path.isdir(os.path.join(root, folder))   # an existing folder, empty or not, is not new
    state = ":present" if present or exists else (":new" if folder else ":not-stated")
    may = " ".join(choice.may_import) if choice.may_import is not None else "not stated"
    where = f" :where {q(choice.where)}" if choice.where and " " in choice.where else ""
    return _say(
        f"(place {q(part.path)} :layer {choice.layer or '-'} :folder {q(folder)} {state} :style {style.id} "
        f":rule {q('placement: ' + choice.what if choice.what else 'layer words of ' + style.id)} :may-import {q(may)}"
        f"{where} :examples {q(examples(folder) if present else '')})",
        sexp,
    )


def _say(fact: str, sexp: bool) -> int:
    """Print a fact, or its text for people (the printer of `place`)."""
    if sexp:
        print(fact)
        return 0
    load_script("architecture")
    from architecture.sexp import keyword, parse, positional

    tokens = parse(fact)
    if tokens[0] != "place":
        print(f"no place: {keyword(tokens, 'reason')}")
        return 0
    folder = keyword(tokens, "folder") or "(no folder stated)"
    state = "a new folder" if ":new" in tokens else ("" if ":present" in tokens else "no folder stated")
    print(f"{folder}/  {keyword(tokens, 'layer')} layer of {keyword(tokens, 'style')}{', ' + state if state else ''}")
    print(f"  because: {keyword(tokens, 'rule')}")
    if keyword(tokens, "where"):
        print(f"  where: {keyword(tokens, 'where')}")
    print(f"  may import: {keyword(tokens, 'may-import')}")
    if keyword(tokens, "examples"):
        print(f"  like: {keyword(tokens, 'examples').replace(' ', ', ')}")
    return 0


def _compare_command(args: list[str], cwd: str) -> int:
    """`wingbox compare [--human]`: the parts of a monorepo side by side, per language."""
    builder = load_script("build_code_graph")
    from architecture.advice import to_sexp
    from architecture.compare import compare, nothing_compared
    from architecture.newproject import language_of
    from architecture.sexp import q

    root = next((folder for folder in _project_folders(cwd)
                 if _has_project_config(folder) or os.path.isfile(_graph_file(folder))), cwd)
    plan = builder.architecture_plan(root, frozenset(builder.SKIP_DIRS), frozenset())
    if isinstance(plan, builder.Err):
        print(f"[wingbox] ERROR: {plan.error}", file=sys.stderr)
        return 1
    languages = {}
    for part in plan.value.parts:
        folder = os.path.join(root, part.path)
        languages[part.path] = language_of(tuple(os.listdir(folder))) if os.path.isdir(folder) else None
    parts, differences, advice = compare(plan.value.parts, {k: v for k, v in languages.items() if v})
    sexp = "--human" not in args
    for item in parts:
        line = f"(compare-part {q(item.part)} :language {item.language} :style {item.style} :layers {q(' '.join(item.layers))})"
        print(line if sexp else f"{item.part:<30} {item.language:<11} {item.style:<15} {' '.join(item.layers)}")
    for item in differences:
        print(f"(compare-diff {item.language} :kind {item.kind} :detail {q(item.detail)})" if sexp
              else f"  {item.language}: {item.kind}: {item.detail}")
    for item in advice:
        print(to_sexp(item) if sexp else f"  advice: {item.reason}")
    nothing = nothing_compared(parts)
    if nothing:   # never an empty answer: say that no part was compared, and why
        print(f"(compare-none :parts {len(plan.value.parts)} :reason {q(nothing)})" if sexp
              else f"nothing to compare: {nothing}")
    return 0


def _learn_command(args: list[str], cwd: str) -> int:
    """`wingbox learn [PART] [--agent|--human] [--sexp] [--again] [--yes]`, `wingbox learn --apply [FILE]`."""
    import hashlib

    builder = load_script("build_code_graph")
    from architecture import agent_learn
    from architecture.detect import is_test_file, judge, split_parts
    from architecture.learn import closest_style, derive, unplaced_folders
    from architecture.library import load_library
    from architecture.plan import layer_folders
    from architecture.repository import list_files
    from architecture.sexp import q
    from architecture.words import DEFAULT_SETTINGS

    sexp, again = "--sexp" in args, "--again" in args
    apply_from = None
    if "--apply" in args:
        index = args.index("--apply")
        apply_from = args[index + 1] if index + 1 < len(args) and not args[index + 1].startswith("--") else "-"
    wanted = [a for i, a in enumerate(args) if not a.startswith("--") and (i == 0 or args[i - 1] != "--apply")]
    mode = agent_learn.learn_mode(tuple(args), os.environ, sys.stdin.isatty(), sys.stdout.isatty())
    root = _find_root(cwd)
    if root is None:
        _no_project(cwd)
        return 1
    library = load_library()
    skip = frozenset(builder.SKIP_DIRS)
    plan = builder.architecture_plan(root, skip, frozenset())
    if isinstance(plan, builder.Err):
        print(f"[wingbox] ERROR: {plan.error}", file=sys.stderr)
        return 1
    paths = list_files(root, skip, frozenset())
    by_path = {part.path: part for part in split_parts(paths, library, roots=plan.value.roots)}
    styled = [p for p in plan.value.parts if p.path in by_path and p.style not in ("declared", "none")
              and (not wanted or p.path in wanted)]

    def top_folders(files: tuple[str, ...]) -> dict[str, list[str]]:
        found: dict[str, list[str]] = {}
        for relative in files:
            segments = relative.split("/")[:-1]
            if segments and segments[0] == "src":
                segments = segments[1:]
            if segments:
                found.setdefault(segments[0], []).append(relative)
        return found

    def folder_paths(files: tuple[str, ...]) -> dict[str, list[str]]:
        """Every folder of the part below its source root (lib/hooks), with the files directly in it."""
        found: dict[str, list[str]] = {}
        for relative in files:
            directory = relative.rsplit("/", 1)[0] if "/" in relative else ""
            directory = directory[4:] if directory.startswith("src/") else ("" if directory == "src" else directory)
            if directory:
                found.setdefault(directory, []).append(relative)
        return found

    if apply_from is not None:
        try:
            text = sys.stdin.read() if apply_from == "-" else Path(os.path.join(cwd, apply_from)).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as error:
            print(f"[wingbox] ERROR: cannot read the answer {apply_from}: {error}", file=sys.stderr)
            return 2
        parts = {p.path: (p.style, frozenset(top_folders(by_path[p.path].files)) | frozenset(folder_paths(by_path[p.path].files)))
                 for p in styled}
        answer = agent_learn.parse_answer(text, parts, library)
        if isinstance(answer, agent_learn.AnswerErr):
            for error in answer.errors:
                print(f"(learn-error {q(error)})" if sexp else f"error: {error}")
            print("(learn-rejected :saved nothing)" if sexp else "The answer was rejected as a whole; nothing was saved. Fix it and send it again.")
            return 2
        return _learn_record(root, plan.value, answer.entries, mode, by_path, top_folders, library, sexp, "--verbose" in args)
    print(f"(learn-mode {mode.mode} :because {q(mode.because)})" if sexp or mode.mode == "agent"
          else f"learn: interactive ({mode.because}); inside a coding agent, /wingbox learn lets the agent read the code and decide the unclear folders")
    search = load_script("code_graph_search")
    graph = search.CodeGraph()
    graph.load(_graph_file(root), root)
    learned_text = _read_text(os.path.join(root, agent_learn.LEARNED_FILE))
    _warn_skipped(agent_learn.LEARNED_FILE, agent_learn.unread_learned(learned_text))
    known = agent_learn.read_learned(learned_text)
    file_module = {search.module_file(graph, module): module for module in graph.nodes}   # once: it probes the disk
    def part_task(part, style_id: str = ""):
        """What to ask about one part: the folders its style (the closest one unless style_id) leaves open."""
        files = by_path[part.path]
        closest = closest_style(judge(files, library))
        if closest is None:
            return None
        style = library.style(style_id or closest.style)
        layers, routing = layer_folders(style, files, DEFAULT_SETTINGS, library)
        base = _replace(part, style=style.id, state="configured", layers=layers, routing_root=routing)
        folders = top_folders(files.files)
        unplaced = unplaced_folders(base, files.files, library)
        weak = {f.folder: f"{f.match} of {f.via}" for f in layers if f.match == "spelling"}
        prefix = "" if part.path == "." else part.path + "/"
        infos, known_rows = [], []
        # Nested folders whose files break a rule, or rest on a guess, at the deepest folder that holds them.
        nested = folder_paths(files.files)
        breaks: dict[str, int] = {}

        module_path = {module: path for path, module in file_module.items()}

        def nested_folder(module: str) -> str:
            path = module_path.get(module, module)[len(prefix):]
            directory = path.rsplit("/", 1)[0] if "/" in path else ""
            return directory[4:] if directory.startswith("src/") else directory

        for item in search.boundary_violations(graph, {m for m in graph.nodes if m.startswith(prefix) or part.path == "."}):
            if item.part != part.path or item.known:
                continue
            for module in (item.source, item.target):
                breaks[nested_folder(module)] = breaks.get(nested_folder(module), 0) + 1
        for module in (m for m in graph.nodes if m.startswith(prefix) or part.path == "."):
            label = search.module_label(graph, module)
            if label.part == part.path and label.match in ("role", "spelling"):
                breaks.setdefault(nested_folder(module), 0)
        asked = sorted(set(unplaced) | (set(weak) & set(folders)))
        deep = sorted((f for f in breaks if f and f in nested and f not in asked), key=lambda f: (-breaks[f], f))
        more = max(0, len(asked) + len(deep) - agent_learn.MAX_FOLDERS)
        asked += deep[: max(0, agent_learn.MAX_FOLDERS - len(asked))]
        for folder in asked:
            members = folders.get(folder) or nested.get(folder, [])
            seen = known.get((part.path, folder))
            if seen and not again and not agent_learn.changed_a_lot(seen[2], len(members)):
                known_rows.append((folder, seen[0], seen[1]))
                continue
            modules = [file_module[prefix + f] for f in members if prefix + f in file_module]
            out_layers: dict[str, int] = {}
            in_layers: dict[str, int] = {}
            ids = set(modules)
            for module in modules:
                for target in search.module_dependencies(graph, module):
                    if target not in ids:
                        layer = search.module_label(graph, target).layer
                        out_layers[layer] = out_layers.get(layer, 0) + 1
                for source in search.module_dependents(graph, module):
                    if source not in ids:
                        layer = search.module_label(graph, source).layer
                        in_layers[layer] = in_layers.get(layer, 0) + 1
            guess = derive(folder.rsplit("/", 1)[-1], tuple(members), style, library, {})
            infos.append(agent_learn.FolderInfo(
                folder, tuple(prefix + f for f in sorted(m for m in members if not is_test_file(m, library))[:3]),
                tuple(sorted(out_layers.items(), key=lambda kv: (-kv[1], kv[0]))),
                tuple(sorted(in_layers.items(), key=lambda kv: (-kv[1], kv[0]))),
                guess.layer if guess else "", weak.get(folder, ""), breaks.get(folder, 0),
            ))
        meanings = tuple(
            (layer.id, "; ".join(p.what for p in style.placements if p.layer == layer.id) or layer.meaning or "-")
            for layer in style.layers
        )
        placed: dict[str, list[str]] = {}
        for f in layers:
            placed.setdefault(f.layer, []).append(f.folder)
        return agent_learn.PartTask(part.path, style.id, closest.score, closest.runner_up, closest.runner_up_score,
                                    meanings, tuple((k, tuple(v)) for k, v in placed.items()), tuple(infos), tuple(known_rows),
                                    more)

    if mode.mode == "human":
        entries = _questionnaire(styled, by_path, part_task, library, "--yes" in args)
        if not entries:
            print("Nothing to learn.")
            return 0
        status = _learn_record(root, plan.value, entries, mode, by_path, top_folders, library, sexp, "--verbose" in args)
        if status == 0 and "--yes" not in args:
            _offer_editor(os.path.join(root, ".wingbox", "config.yaml"))
        return status
    tasks = [task for task in (part_task(part) for part in styled) if task is not None]
    facts = agent_learn.task_facts(tuple(tasks), "wingbox learn --apply < answer.sexp   (or: wingbox learn --apply answer.sexp)")
    print("\n".join(facts) if sexp else agent_learn.task_text(facts), end="\n" if sexp else "")
    return 0


def _read_text(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:   # as _store: bytes never stop it
            return handle.read()
    except FileNotFoundError:
        return ""


class _quiet:
    """Silence stdout and stderr at the file descriptor level (the parser processes print there too)."""

    def __init__(self, verbose: bool) -> None:
        self.verbose = verbose
        self.saved: list[int] = []

    def __enter__(self) -> None:
        if self.verbose:
            return
        sys.stdout.flush()
        sys.stderr.flush()
        null = os.open(os.devnull, os.O_WRONLY)
        for fd in (1, 2):
            self.saved.append(os.dup(fd))
            os.dup2(null, fd)
        os.close(null)
        self.streams = (sys.stdout, sys.stderr)
        self.sink = open(os.devnull, "w", encoding="utf-8", newline="\n")
        sys.stdout = sys.stderr = self.sink

    def __exit__(self, *exc: object) -> None:
        if self.verbose:
            return
        sys.stdout, sys.stderr = self.streams
        self.sink.close()
        for fd, saved in zip((1, 2), self.saved):
            os.dup2(saved, fd)
            os.close(saved)


def _learn_record(root: str, plan, entries: tuple, mode, by_path: dict, top_folders, library, sexp: bool,
                  verbose: bool = False) -> int:
    """Write an accepted answer: config (never over a user entry), learned.sexp, decisions, .gitignore; rebuild."""
    from architecture import agent_learn
    from architecture.config import CONFIG_FILE, ConfigOk, read_config, render_config
    from architecture.detect import judge
    from architecture.learn import closest_style
    from architecture.plan import LayerFolder, RepositoryPlan, layer_folders
    from architecture.repository import list_files, text_reader
    from architecture.sexp import q
    from architecture.words import DEFAULT_SETTINGS

    builder = load_script("build_code_graph")
    config = read_config(text_reader(root), library)
    stated = {(p.path, folder): layer for p in config.parts for layer, folders in p.layers for folder in folders} \
        if isinstance(config, ConfigOk) else {}
    today = date.today().isoformat()
    out: list[str] = []
    parts = []
    for part in plan.parts:
        mine = [e for e in entries if e.part == part.path]
        style = next((library.style(e.value).id for e in mine if e.kind == "style"), part.style)
        if style != part.style:
            # The layers of the part were those of its old style: the new style places the folders its own
            # words name, and what the config stated for the old style no longer holds.
            files = by_path.get(part.path)
            placed, routing = layer_folders(library.style(style), files, DEFAULT_SETTINGS, library) if files else ((), ())
            part = _replace(part, layers=placed, routing_root=routing)
            stated = {key: layer for key, layer in stated.items() if key[0] != part.path}
            out.append(f"(learn-style {q(part.path)} {style})")
        taught = []
        for e in mine:
            if e.kind != "layer":
                continue
            if (part.path, e.folder) in stated:
                out.append(f"(learn-kept {q(part.path)} {q(e.folder)} {stated[(part.path, e.folder)]} :reason \"stated in {CONFIG_FILE}\")")
                continue
            taught.append(LayerFolder(e.folder, e.value, "learned", f"{'agent' if mode.mode == 'agent' else 'person'}: {e.because}", 0))
            out.append(f"(learn-learned {q(part.path)} {q(e.folder)} {e.value} :because {q(e.because)})")
        parts.append(_replace(part, style=style, layers=tuple(taught) + tuple(f for f in part.layers if f.folder not in {t.folder for t in taught})))
    styles = {}
    for part in plan.parts:
        files = by_path.get(part.path)
        closest = closest_style(judge(files, library)) if files else None
        styles[part.path] = (part.style, closest.score if closest else 0.0)
    counts = {(e.part, e.folder): sum(1 for f in by_path[e.part].files
                                      if f.startswith(e.folder + "/") or f.startswith("src/" + e.folder + "/"))
              for e in entries if e.folder}
    skip = frozenset(builder.SKIP_DIRS)
    text = _with_kept_keys(root, render_config(RepositoryPlan(tuple(parts), plan.roots), library, today,
                                               list_files(root, skip, frozenset())))
    refused = _config_refused(text, library)
    if refused:
        print(f"[wingbox] ERROR: {refused}; nothing was saved", file=sys.stderr)
        return 1
    try:
        _prepare_wingbox(root)
        with _platform().open_unlinked(os.path.join(root, CONFIG_FILE), "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        with _platform().open_unlinked(os.path.join(root, agent_learn.LEARNED_FILE), "a", encoding="utf-8", newline="\n") as handle:
            handle.write("\n".join(agent_learn.learned_lines(entries, today, mode, styles, counts)) + "\n")
    except OSError as error:
        print(f"[wingbox] ERROR: {error}", file=sys.stderr)
        return 1
    unlogged = _append(_store(root)[0], [
        f"(learned-by-agent {q(e.part)} {q(e.folder)} {e.value} :because {q(e.because)} :mode {mode.mode} :at {today})"
        for e in entries if e.kind == "layer" and (e.part, e.folder) not in stated
    ])
    if unlogged and _platform().linked_part(_store(root)[0]):
        # The decision log is a symbolic link: nothing was written through it, and the command says so.
        print(f"[wingbox] ERROR: {unlogged}", file=sys.stderr)
        return 1
    with _quiet(verbose):
        status = _build(build_arguments([root], root))
    search = load_script("code_graph_search")
    graph = search.CodeGraph()
    graph.load(_graph_file(root), root)
    breaks = search.boundary_violations(graph, set(graph.nodes))
    violations = len({(b.source, b.target) for b in breaks if b.severity != "candidate" and not b.known
                      and search._layer_is_certain(graph, b.source) and search._layer_is_certain(graph, b.target)
                      and not search.is_type_only_import(graph, b.source, b.target)})
    out.append(f"(learn-result :build {'ok' if status == 0 else 'failed'} :violations {violations})")
    out.append(f"(learn-saved {q('.wingbox/')} :commit \"config.yaml learned.sexp decisions.sexp baseline.sexp\")")
    if status != 0:
        # The answer is saved, but the graph is not the one it describes: the caller must not read success.
        print(f"[wingbox] ERROR: the build after learn failed (status {status}): run `wingbox build` to see why",
              file=sys.stderr)
    if sexp:
        print("\n".join(out))
        return 1 if status != 0 else 0
    from architecture.sexp import keyword, parse

    for fact in out:
        t = parse(fact)
        if t[0] == "learn-learned":
            print(f"learned {t[2]}/ -> {t[3]} ({keyword(t, 'because')})")
        elif t[0] == "learn-kept":
            print(f"kept {t[2]}/ -> {t[3]} ({keyword(t, 'reason')})")
        elif t[0] == "learn-style":
            print(f"style of {t[1]}: {t[2]}")
        elif t[0] == "learn-result":
            print(f"rebuilt: violations: {keyword(t, 'violations')}" if status == 0 else "not rebuilt: the build failed")
        elif t[0] == "learn-saved":
            print("saved in .wingbox/ - commit config.yaml, learned.sexp, decisions.sexp and baseline.sexp to share it")
    return 1 if status != 0 else 0


def _ask(prompt: str, default: str) -> str:
    """One answer from the person; an empty line or the end of input means the default."""
    print(prompt, end="", flush=True)
    line = sys.stdin.readline()
    if not line:
        print()
    return line.strip() or default


def _questionnaire(parts, by_path, part_task, library, accept: bool) -> tuple:
    """A person in a terminal: the style of each part among its candidates, then one question per open folder.

    accept (--yes) takes the closest style and each folder's guess (unknown without one) without asking.
    Returns the answer as the entries an agent's answer gives.
    """
    from architecture import agent_learn
    from architecture.detect import judge

    entries: list = []
    for part in parts:
        judgement = judge(by_path[part.path], library)
        scores = sorted({s.style: s for s in (*judgement.candidates, *judgement.near)}.values(),
                        key=lambda s: (judgement.best is None or s.style != judgement.best.style, -s.score, s.style))[:4]
        task = part_task(part)
        if task is None or not scores:
            continue
        style_id = task.style
        if not accept:
            print(f"\nPart {part.path}: which style does it follow?")
            for number, score in enumerate(scores, start=1):
                style = library.style(score.style)
                summary = (style.summary.split(". ")[0].rstrip(".") + ".") if style and style.summary else ""
                print(f"  {number}) {score.style} {score.score:.2f} - {summary}")
            names = [score.style for score in scores]
            while True:
                answer = _ask(f"Style [1 = {style_id}]: ", "1")
                if answer.isdigit() and 1 <= int(answer) <= len(names):
                    chosen = names[int(answer) - 1]
                    break
                if library.style(answer) is not None:
                    chosen = library.style(answer).id
                    break
                print(f"  answer a number from 1 to {len(names)} or a style name")
            if chosen != style_id:
                task = part_task(part, chosen) or task
                style_id = chosen
        entries.append(agent_learn.Entry("style", part.path, "", style_id,
                                         "operator: closest style (--yes)" if accept else "operator: chosen in the questionnaire"))
        layers = [layer for layer, _ in task.layers]
        for info in task.folders:
            default = info.guess or "unknown"
            if accept:
                answer = default
            else:
                print(f"\n  {part.path}: folder {info.folder}/  files: {' '.join(info.files) or '-'}")
                print(f"    imports: {agent_learn._counts(info.imports) or 'none'}; "
                      f"imported by: {agent_learn._counts(info.imported_by) or 'none'}")
                while True:
                    answer = _ask(f"    layer ({', '.join(layers)}, unknown) [{default}]: ", default)
                    if answer in layers or answer == "unknown":
                        break
                    print(f"    one of: {', '.join(layers)}, unknown")
            if answer == "unknown":
                entries.append(agent_learn.Entry("unknown", part.path, info.folder, "", "operator: does not know"))
            else:
                why = "operator: guess accepted (--yes)" if accept else "operator: answered in the questionnaire"
                entries.append(agent_learn.Entry("layer", part.path, info.folder, answer, why))
    return tuple(entries)


def _offer_editor(path: str) -> None:
    """At the end of the questionnaire: open the config in $VISUAL or $EDITOR for a final look."""
    import subprocess

    if _ask(f"\nOpen {path} in your editor for a final look? [y/N]: ", "n").lower() not in ("y", "yes"):
        return
    command = editor_command(os.environ.get("VISUAL") or os.environ.get("EDITOR") or "", os.name == "nt")
    if not command:
        print(f"no editor set (EDITOR or VISUAL); the file is {path}")
        return
    try:
        subprocess.run([shutil.which(command[0]) or command[0], *command[1:], path], check=False)
    except OSError as error:
        print(f"[wingbox] ERROR: cannot start {command[0]}: {error}", file=sys.stderr)


def editor_command(editor: str, windows: bool) -> list[str]:
    """The editor as an argument list: POSIX shell words, or on Windows a path that may hold spaces and
    backslashes (quoted parts kept whole); notepad when nothing is set on Windows."""
    import shlex

    editor = editor.strip()
    if not editor:
        return ["notepad"] if windows else []
    if not windows:
        return shlex.split(editor)
    if os.path.isfile(editor):
        return [editor]
    return [part.strip('"') for part in shlex.split(editor, posix=False)]


def write_outputs(root: str, graph_path: str) -> OutputsResult:
    """Write .wingbox/REPORT.md and .wingbox/map.html from a built code graph."""
    from wingbox import freshness, map_page, overview

    search = load_script("code_graph_search")
    graph = search.CodeGraph()
    loaded = graph.load(graph_path, root)
    if isinstance(loaded, search.MapLoadErr):
        return OutputsFailed(f"cannot read {graph_path}: {loaded.error}")
    shown = record_decisions(root, graph_path, search.advice_items(graph)[0])
    if isinstance(shown, str):
        return OutputsFailed(shown)
    view = overview.build_overview(graph, search, os.path.basename(os.path.normpath(root)) or root, advice=shown)
    view = replace(
        view,
        skipped_languages=_skipped_languages(load_script("build_code_graph"), root),
        not_parsed=_not_parsed_languages(root),
    )
    generated = date.today().isoformat()
    report = freshness.report_path(root)
    page = freshness.map_path(root)
    directory = os.path.dirname(page)
    portable = _platform()
    try:
        # Never through a symbolic link at .wingbox or below it (a clone may hold one): LinkRefused, an OSError.
        portable.make_folder(directory)
        with portable.open_unlinked(report, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(overview.render_report(view, generated, _version()))
        with portable.open_unlinked(page, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(map_page.render_map(view, generated, _version(), map_page.read_assets()))
    except OSError as error:
        return OutputsFailed(f"cannot write {directory}: {error}")
    return OutputsWritten(report=report, page=page)


@dataclass(frozen=True)
class InitArguments:
    root: str
    force: bool
    sexp: bool
    language: str = ""
    style: str = ""
    yes: bool = False
    scaffold: bool = False
    details: bool = False


def init_arguments(args: list[str], cwd: str) -> InitArguments | str:
    """Arguments of `wingbox init [PATH] [--force] [--sexp]`, or an error."""
    flags = ("--force", "--sexp", "--yes", "--scaffold", "--details")
    values: dict[str, str] = {}
    rest: list[str] = []
    index = 0
    while index < len(args):
        if args[index] in ("--language", "--style"):
            if index + 1 >= len(args):
                return f"{args[index]} requires a value"
            values[args[index]] = args[index + 1]
            index += 2
            continue
        if args[index] not in flags:
            rest.append(args[index])
        index += 1
    unknown = [argument for argument in rest if argument.startswith("-")]
    if unknown:
        return f"unknown option {unknown[0]}"
    if len(rest) > 1:
        return "init takes one PATH"
    root = os.path.realpath(os.path.join(cwd, rest[0])) if rest else os.path.realpath(cwd)
    if not os.path.isdir(root):
        return f"{root} is not a directory"
    return InitArguments(
        root, "--force" in args, "--sexp" in args, values.get("--language", ""),
        values.get("--style", ""), "--yes" in args, "--scaffold" in args, "--details" in args,
    )


def _graph_advice(root: str) -> tuple:
    """Advice of the last build (move, fix-violation), when .wingbox/index.sexp exists."""
    path = _graph_file(root)
    if not os.path.isfile(path):
        return ()
    search = load_script("code_graph_search")
    graph = search.CodeGraph()
    loaded = graph.load(path, root)
    if isinstance(loaded, search.MapLoadErr):
        print(f"[wingbox] WARNING: {path} not read: {loaded.error}", file=sys.stderr)
        return ()
    return search.advice_items(graph)[0]


def _home_defaults(library) -> dict[str, str]:
    """language -> favourite style, from $HOME/.wingbox/config.yaml (`defaults:`)."""
    path = os.path.join(str(Path.home()), ".wingbox", "config.yaml")
    if not os.path.isfile(path):
        return {}
    try:
        import yaml
    except ImportError as error:
        print(f"[wingbox] WARNING: {path} not read: {error}", file=sys.stderr)
        return {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = yaml.safe_load(handle) or {}
    except (OSError, ValueError, yaml.YAMLError, RecursionError) as error:
        print(f"[wingbox] WARNING: {path} not read: {str(error).splitlines()[0] if str(error) else type(error).__name__}",
              file=sys.stderr)
        return {}
    defaults = data.get("defaults", {}) if isinstance(data, dict) else {}
    return {str(k): str(v) for k, v in defaults.items() if library.style(str(v)) is not None} if isinstance(defaults, dict) else {}


def _siblings(root: str, library) -> tuple[dict[str, str], str]:
    """(part -> style, language of each part) of the nearest parent folder with the config of a project,
    inside the repository of root: a .wingbox/config.yaml above the folder that holds .git, in the home
    folder, or without `parts:` is not the config of this project."""
    from architecture.config import CONFIG_FILE, ConfigOk, parse_config
    from architecture.newproject import language_of
    from architecture.repository import read_text_file

    for parent in _project_folders(root, within_repository=True)[1:]:
        if _has_project_config(parent):
            text = read_text_file(parent, CONFIG_FILE)
            parsed = parse_config(text, library) if isinstance(text, str) else None
            if not isinstance(parsed, ConfigOk):
                return {}, parent
            found = {}
            for part in parsed.parts:
                folder = os.path.join(parent, part.path)
                names = tuple(os.listdir(folder)) if os.path.isdir(folder) else ()
                if os.path.realpath(folder) != root:
                    found[part.path] = (part.style, language_of(names))
            return {p: v for p, v in found.items()}, parent
    return {}, ""


def _init_new_project(parsed: "InitArguments", library) -> int:
    """`wingbox init` in a folder without source files: choose a language and a style, write the config."""
    from architecture.config import CONFIG_FILE, ConfigOk, add_parts, parse_config, render_config, with_header
    from architecture.declared import NotRead
    from architecture.init import NEXT_STEP
    from architecture.newproject import LANGUAGES, choices
    from architecture.plan import PartPlan, RepositoryPlan
    from architecture.sexp import q
    from architecture.target import target_layout

    from architecture.newproject import language_of

    interactive = sys.stdin.isatty()
    language = parsed.language or language_of(tuple(os.listdir(parsed.root))) or ""
    if not language and interactive:
        print(f"Language of the new project ({', '.join(LANGUAGES)}): ", end="")
        language = sys.stdin.readline().strip()
    if not language:
        print(f"(init-languages {q(' '.join(LANGUAGES))})")
        print('(init-needs "--language LANGUAGE --style STYLE --yes")')
        return 2
    siblings, repo_root = _siblings(parsed.root, library)
    same_language = {part: style for part, (style, lang) in siblings.items() if lang in (language, None)}
    offered = choices(library, language, same_language, _home_defaults(library))
    style_id, origin = parsed.style, "--style"
    if not style_id and parsed.yes and offered:
        style_id, origin = offered[0].style, offered[0].origin   # --yes takes the first choice (siblings, home, library)
    if not style_id and interactive:
        for number, choice in enumerate(offered, start=1):
            style = library.style(choice.style)
            note = f" ({choice.origin}: {choice.note})" if choice.note else (f" ({choice.origin})" if choice.origin != "library" else "")
            print(f"  {number}. {choice.style}: {style.name if style else ''}{note}")
        print("Style number [1]: ", end="")
        answer = sys.stdin.readline().strip() or "1"
        if not answer.isdigit() or not 1 <= int(answer) <= len(offered):
            print(f"[wingbox] ERROR: no style number {answer}", file=sys.stderr)
            return 2
        style_id, origin = offered[int(answer) - 1].style, offered[int(answer) - 1].origin
    if not style_id:
        for number, choice in enumerate(offered, start=1):
            style = library.style(choice.style)
            note = f" :note {q(choice.note)}" if choice.note else ""
            print(f"(init-choice {number} {choice.style} :language {language} :from {choice.origin}{note} "
                  f":name {q(style.name if style else '')} :source {q(style.cite() if style else '')})")
        print(f"(init-needs {q(f'--language {language} --style STYLE --yes')})")
        return 2
    style = library.style(style_id)
    if style is None:
        print(f"[wingbox] ERROR: unknown style {style_id}", file=sys.stderr)
        return 2
    # Inside a repository with a root .wingbox/config.yaml the new package is a part of that file.
    in_repo = bool(repo_root) and os.path.isfile(os.path.join(repo_root, CONFIG_FILE))
    base = repo_root if in_repo else parsed.root
    part_path = os.path.relpath(parsed.root, base).replace(os.sep, "/") if in_repo else "."
    config_path = os.path.join(base, CONFIG_FILE)
    if not in_repo and os.path.exists(config_path) and not parsed.force:
        if _init_gitignore(base):
            return 1
        print(f"(arch-config-kept {q(CONFIG_FILE)} :reason {q('the file exists; wingbox init --force rewrites it')})")
        return 0
    if interactive and not parsed.yes:
        print(f"Write {style.id} for {part_path if in_repo else 'this project'} into {CONFIG_FILE}? [Y/n]: ", end="")
        if sys.stdin.readline().strip().lower() not in ("", "y", "yes"):
            return 1
    parent = part_path.split("/")[-2] if "/" in part_path else ""
    level = "component" if parent.lower() in {n.lower() for n in library.c4.component_folders} else "container"
    part = PartPlan(path=part_path, kind=f"new {language} project", level=level, files=0, style=style.id, state="configured",
                    origin="config", score=None, judgement=None, layers=(), routing_root=(), declared=None)
    text = render_config(RepositoryPlan(parts=(part,), roots=("",)), library, date.today().isoformat(), (),
                         with_target=True, chosen=origin)
    if in_repo:
        from architecture.repository import read_text_file

        existing = read_text_file(base, CONFIG_FILE)
        if not isinstance(existing, str):
            why = existing.reason if isinstance(existing, NotRead) else "the file is gone"
            print(f"[wingbox] ERROR: cannot read {config_path}: {why}", file=sys.stderr)
            return 1
        listed = parse_config(existing, library)
        if isinstance(listed, ConfigOk) and any(item.path == part_path for item in listed.parts):
            print(f"(arch-config-kept {q(CONFIG_FILE)} :reason {q(f'part {part_path} is listed in the file')})")
            return 0
        text = with_header(add_parts(existing, text), library, date.today().isoformat())
    else:
        text = _with_kept_keys(base, text)
    refused = _config_refused(text, library)
    if refused:
        print(f"[wingbox] ERROR: {refused}" + ("; add the part to the file by hand" if in_repo else ""), file=sys.stderr)
        return 1
    try:
        _prepare_wingbox(os.path.dirname(os.path.dirname(config_path)))
        with _platform().open_unlinked(config_path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
    except OSError as error:
        print(f"[wingbox] ERROR: cannot write {config_path}: {error}", file=sys.stderr)
        return 1
    fact = (f"(init-new-project {q(part_path)} :language {language} :style {style.id} :from {q(origin)} "
            f":level {level} :config {q(os.path.relpath(config_path, parsed.root))})")
    if _assistant_setup(base, parsed.sexp):
        return 1
    print(fact if parsed.sexp else
          f"{part_path if in_repo else 'new project'}: {style.id} ({origin}), {language}, {level}\n"
          f"wrote {os.path.relpath(config_path, parsed.root)}\n{NEXT_STEP}")
    if parsed.scaffold:
        for item in target_layout(_replace(part, path="."), (), library):
            if "<" in item.folder:
                continue
            os.makedirs(os.path.join(parsed.root, item.folder), exist_ok=True)
            print(f"(init-scaffold {q(item.folder)})" if parsed.sexp else f"created {item.folder}/")
    return 0


def _replace(item, **changes):
    import dataclasses

    return dataclasses.replace(item, **changes)


def _init_from_folders(args: list[str], cwd: str) -> int:
    """`wingbox init --from-folders PART [--force] [--sexp]`: for a part no layer style fits, write its
    layers into .wingbox/config.yaml from the order of its folders in the graph."""
    index = args.index("--from-folders")
    part = args[index + 1] if index + 1 < len(args) and not args[index + 1].startswith("-") else ""
    others = [argument for position, argument in enumerate(args) if position not in (index, index + 1 if part else index)]
    unknown = [argument for argument in others if argument not in ("--force", "--sexp")]
    if not part or unknown:
        print("[wingbox] ERROR: usage: wingbox init --from-folders PART [--force] [--sexp]  (PART: a folder, "
              "\".\" for the repository)" + (f"; unknown argument {unknown[0]}" if unknown else ""), file=sys.stderr)
        return 2
    force, sexp = "--force" in others, "--sexp" in others
    root = _find_root(cwd)
    if root is None or not os.path.isfile(_graph_file(root)):
        print("[wingbox] ERROR: no code graph here: the layers are read from it. Run `wingbox build .` first, "
              "then this command again.", file=sys.stderr)
        return 1
    builder = load_script("build_code_graph")
    search = load_script("code_graph_search")
    load_script("architecture")
    from architecture.config import CONFIG_FILE, layer_names, render_config
    from architecture.declared import layers_from_order
    from architecture.library import load_library
    from architecture.plan import DECLARED, DeclaredRules, PartPlan, RepositoryPlan
    from architecture.repository import list_files
    from architecture.sexp import q

    part = os.path.relpath(os.path.realpath(os.path.join(cwd, part)), root).replace(os.sep, "/")
    if part.startswith(".."):
        print(f"[wingbox] ERROR: {part} is outside the project at {root}", file=sys.stderr)
        return 2
    graph = search.CodeGraph()
    loaded = graph.load(_graph_file(root), root)
    if isinstance(loaded, search.MapLoadErr):
        print(f"[wingbox] ERROR: {_graph_file(root)} not read: {loaded.error}", file=sys.stderr)
        return 1
    found = search.folder_layers(graph, part)
    if isinstance(found, str):
        print(f"(layers-from-folders-none {q(part)} :reason {q(found)})" if sexp else f"Nothing written: {found}.")
        return 1
    names = layer_names(tuple(found.folders))   # the folder names, as words a layer name may be
    order = tuple((names[folder], (folder,)) for folder in found.folders)
    skip = frozenset(builder.SKIP_DIRS)
    plan = builder.architecture_plan(root, skip, frozenset())
    if isinstance(plan, builder.Err):
        print(f"[wingbox] ERROR: {plan.error}", file=sys.stderr)
        return 1
    existing = next((item for item in plan.value.parts if item.path == found.part), None)
    facts = [
        f"(layers-from-folders {_atom(found.part)} :folders {len(found.folders)} :files {found.files})",
        f"(layer-order {_atom(found.part)} {' '.join(_atom(names[folder]) for folder in found.folders)})",
        *(f"(upward {_atom(found.part)} {_atom(names[a])} {_atom(names[b])} :imports {count})" for a, b, count in found.upward),
    ]
    written = False
    if existing is not None and existing.has_rules and not force:
        facts.append(f"(arch-config-kept {q(CONFIG_FILE)} :reason "
                     f"{q(f'part {found.part} has layer rules ({existing.style}); --force replaces them')})")
    else:
        base = "" if found.part == "." else found.part
        rules = DeclaredRules(files=(), layers=layers_from_order(CONFIG_FILE, base, order), not_read=(),
                              baseline=frozenset(), baseline_file="")
        new = PartPlan(
            path=found.part, kind=existing.kind if existing else "folder", level=existing.level if existing else "component",
            files=found.files, style=DECLARED, state="declared", origin="declared", score=None, judgement=None,
            layers=(), routing_root=(), declared=rules,
        )
        parts = tuple(new if item.path == found.part else item for item in plan.value.parts)
        if existing is None:
            parts = tuple(sorted((*parts, new), key=lambda item: item.path))
        roots = tuple(sorted({*plan.value.roots, base}, key=lambda item: (-len(item), item)))
        text = _with_kept_keys(root, render_config(RepositoryPlan(parts, roots), load_library(), date.today().isoformat(),
                                                   list_files(root, skip, frozenset())))
        refused = _config_refused(text, load_library())
        if refused:
            print(f"[wingbox] ERROR: {refused}", file=sys.stderr)
            return 1
        try:
            _prepare_wingbox(root)
            with _platform().open_unlinked(os.path.join(root, CONFIG_FILE), "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
        except OSError as error:
            print(f"[wingbox] ERROR: cannot write {CONFIG_FILE}: {error}", file=sys.stderr)
            return 1
        written = True
        facts.append(f"(arch-config-written {_atom(CONFIG_FILE)})")
    if _init_gitignore(root):
        return 1
    if sexp:
        print("\n".join(facts))
        return 0
    layers = ", ".join(names[folder] for folder in found.folders)
    lines = [
        f"Layers of {found.part} from its folders, lowest first: {layers}",
        f"  {len(found.folders)} folders, {found.files} source files. A file may depend on its own layer and on the layers below it.",
    ]
    if found.upward:
        total = sum(count for _a, _b, count in found.upward)
        lines.append(f"Imports that go upward under this order ({total}):")
        lines += [f"  {names[a]} -> {names[b]}: {count}" for a, b, count in found.upward]
    else:
        lines.append("No import goes upward under this order.")
    if written:
        lines += [
            f"Written: {CONFIG_FILE} (part {found.part}: style declared, order). Reorder the entries by hand where the order is wrong.",
            "Next: wingbox build .   then   wingbox boundaries   (the upward imports are its violations);",
            "      wingbox align --learn   accepts the ones of today into .wingbox/baseline.sexp, so that only new ones are reported.",
        ]
    else:
        lines.append(f"Not written: part {found.part} has layer rules already ({existing.style}); --force replaces them.")
    print("\n".join(lines))
    return 0


def _init(args: list[str], cwd: str) -> int:
    if "--from-folders" in args:
        return _init_from_folders(args, cwd)
    parsed = init_arguments(args, cwd)
    if isinstance(parsed, str):
        print(f"[wingbox] ERROR: {parsed}", file=sys.stderr)
        return 2
    root, force, sexp = parsed.root, parsed.force, parsed.sexp
    builder = load_script("build_code_graph")
    load_script("architecture")
    from architecture.config import CONFIG_FILE, render_config
    from architecture.init import init_facts, render_text
    from architecture.library import load_library
    from architecture.plan import detect_plan
    from architecture.repository import list_files, text_reader
    from architecture.sexp import q

    skip = frozenset(builder.SKIP_DIRS)
    ignored = builder.load_git_ignored_paths(root, skip)
    if isinstance(ignored, builder.GitIgnoreUnavailable):
        print(f"[wingbox] {builder._ignore_note(ignored.reason)}", file=sys.stderr)
        ignored_paths: frozenset[str] = frozenset()
    else:
        ignored_paths = ignored.paths
    library = load_library()
    paths = list_files(root, skip, ignored_paths)
    from architecture.detect import is_source

    if not any(is_source(path) for path in paths):
        return _init_new_project(parsed, library)
    plan = detect_plan(paths, text_reader(root), library)
    config_path = os.path.join(root, CONFIG_FILE)
    if os.path.exists(config_path) and not force:
        config_line = f"(arch-config-kept {q(CONFIG_FILE)} :reason {q('the file exists; wingbox init --force rewrites it')})"
    else:
        text = _with_kept_keys(root, render_config(plan, library, date.today().isoformat(), paths))
        refused = _config_refused(text, library)
        if refused:
            print(f"[wingbox] ERROR: {refused}", file=sys.stderr)
            return 1
        try:
            _prepare_wingbox(os.path.dirname(os.path.dirname(config_path)))
            with _platform().open_unlinked(config_path, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
        except OSError as error:
            print(f"[wingbox] ERROR: cannot write {config_path}: {error}", file=sys.stderr)
            return 1
        config_line = f"(arch-config-written {q(CONFIG_FILE)})"
    from architecture.decisions import read_store, visible

    store = read_store(_store(root)[1])
    facts = init_facts(plan, library, config_line, paths, _graph_advice(root), lambda items: visible(store, items),
                       details=parsed.details)
    if not sexp and _assistant_setup(root, sexp):
        return 1
    print("\n".join(facts) if sexp else render_text(facts, library.index.min_source_files), end="\n" if sexp else "")
    return _assistant_setup(root, sexp) if sexp else 0


def _init_gitignore(root: str) -> int:
    from wingbox.install import append_wingbox_ignore

    path = os.path.join(root, ".gitignore")
    try:
        append_wingbox_ignore(path, project=True)
    except OSError as error:
        print(f"[wingbox] ERROR: cannot update {path}: {error}", file=sys.stderr)
        return 1
    return 0


def _assistant_setup(root: str, sexp: bool) -> int:
    """Save .wingbox/assistant-setup.md and print it (a fact with --sexp) before the report of init: the lines a team
    may add by hand to the repository's own files."""
    from wingbox import install

    path = os.path.join(root, *install.ASSISTANT_SETUP_FILE.split("/"))
    text = install.assistant_setup_text()
    try:
        _prepare_wingbox(root)
        with _platform().open_unlinked(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
    except OSError as error:
        print(f"[wingbox] ERROR: cannot write {path}: {error}", file=sys.stderr)
        return 1
    if _init_gitignore(root):
        return 1
    if sexp:
        print(f'(init-assistant-setup "{install.ASSISTANT_SETUP_FILE}" :for "AGENTS.md CLAUDE.md .claude/settings.json")')
    else:
        print(f"To have every member's assistant use Wingbox here, a person may add these lines by hand "
              f"(saved in {install.ASSISTANT_SETUP_FILE}; Wingbox writes none of them):\n\n{text}")
    return 0


def _build(arguments: list[str]) -> int:
    from wingbox import freshness

    builder = load_script("build_code_graph")
    options = builder.parse_builder_options(arguments)
    if not isinstance(options, builder.Ok):
        print(f"[wingbox] build: {options.error}\n{BUILD_USAGE}", file=sys.stderr)
        return 2
    root = options.value.root
    # A .wingbox that is a symbolic link is refused before anything is built: main() prints which link.
    _platform().refuse_links(freshness.state_directory(root))
    # The build clears the marks of the hooks it includes.
    generation = freshness.read_state(root).generation
    status = int(builder.main(arguments))
    if status == 0:
        excluded = tuple(sorted(options.value.skip_directories - frozenset(builder.SKIP_DIRS)))
        freshness.record_build(root, generation, excluded)
    return _build_outputs(builder, status, options.value)


def _build_outputs(builder: ModuleType, status: int, options) -> int:
    if status != 0:
        return status
    outputs = write_outputs(options.root, options.output_path)
    if isinstance(outputs, OutputsFailed):
        print(f"[wingbox] ERROR: report and map not written: {outputs.error}", file=sys.stderr)
        return 1
    relative = os.path.relpath(outputs.page, options.root).replace(os.sep, "/")
    print(f"[wingbox] Report  {os.path.relpath(outputs.report, options.root).replace(os.sep, '/')}")
    print(f"[wingbox] Map     {relative}  (wingbox open shows it in a browser)")
    for display, name, files in _skipped_languages(builder, options.root):
        print(f"[wingbox] Skipped {files} {display} file{'' if files == 1 else 's'}: the {display} parser is not "
              f"installed. Run {builder.install_command(name)}, then wingbox build")
    return 0


def _not_parsed_languages(root: str) -> tuple[tuple[str, int], ...]:
    """(language, files) of the files of root in languages Wingbox has no parser for, as the last build counted them."""
    try:
        with open(os.path.join(root, ".wingbox", "graph-unparsed.sexp"), "r", encoding="utf-8") as handle:
            return load_script("source_kinds").read_not_parsed(handle.read())
    except OSError:
        return ()


def _skipped_languages(builder: ModuleType, root: str) -> tuple[tuple[str, str, int], ...]:
    """(display name, language, files) of each language the last build of root left out."""
    from wingbox import freshness, overview

    display = {language.name: language.display_name for language in builder.LANGUAGES}
    return overview.skipped_languages(freshness.skipped_languages_line(root), display)


def _open_command(rest: list[str], cwd: str) -> int:
    """`wingbox open [PATH]`: .wingbox/map.html of the project at or above PATH, in the browser."""
    import webbrowser

    from wingbox import freshness

    if any(argument in ("-h", "--help") for argument in rest):
        print("usage: wingbox open [PATH]\n\nOpen .wingbox/map.html of the project at or above PATH (default: the "
              "current folder)\nin the browser; print its path when there is no browser.")
        return 0
    start = os.path.normpath(os.path.join(cwd, rest[0])) if rest else cwd
    root = freshness.find_project(start)
    if root is None:
        print(f"[wingbox] {freshness.no_project_message(start)}", file=sys.stderr)
        return 1
    page = freshness.map_path(root)
    if not os.path.isfile(page):
        print(f"[wingbox] no map in {os.path.dirname(page)}: run wingbox build {root}", file=sys.stderr)
        return 1
    try:
        opened = webbrowser.open("file://" + page)
    except webbrowser.Error:
        opened = False
    print(page if not opened else f"[wingbox] Opened {page}")
    return 0


def _print_facts(facts: list, sexp: bool) -> None:
    from wingbox.facts import render_sexp, render_text

    sys.stdout.write(render_sexp(facts) if sexp else render_text(facts, str(Path.home())))


def _machine(cwd: str):
    from wingbox import install

    return install.Machine(
        home=str(Path.home()),
        cwd=cwd,
        version=_version(),
        skill_files=read_skill_files(skill_directory(_PACKAGE_DIR)),
        hook_program=global_hook_program(sys.argv[0], sys.executable),
    )


def _install_command(command: str, rest: list[str], cwd: str) -> int:
    from wingbox import install

    if any(argument in ("-h", "--help") for argument in rest):
        print(install.__doc__)
        return 0
    options = install.parse_arguments("install" if command == "install" else "uninstall", rest)
    if isinstance(options, install.UsageError):
        print(f"[wingbox] {command}: {options.message}", file=sys.stderr)
        return 2
    machine = _machine(cwd)
    unreadable = install.record_failure(machine.home, options.command)
    if unreadable is not None:   # before the list is shown: the record says what an earlier install chose
        _print_facts([unreadable], options.sexp)
        return 1
    if options.command == "install":
        chosen = _install_choice(options, machine)
        if chosen is None:
            print("nothing installed")
            return 0
        options = chosen
    facts = install.install(options, machine) if options.command == "install" else install.uninstall(options, machine)
    _print_facts(facts, options.sexp)
    return install.exit_status(facts)


def _install_choice(options, machine):
    """Show the install checklist and return the choices, or None when the person quits."""
    import dataclasses

    from wingbox import checklist, install

    assistants = install.chosen_assistants(options, machine)
    without = options.without if options.without is not None else install.recorded_without(machine.home)
    home = os.path.abspath(machine.home)
    items = install.install_items(home, assistants, without)
    if items:
        items.append(install.Item("Git", "global-gitignore", "", options.global_gitignore))
    if options.dry_run and not options.sexp:
        print("Wingbox would put these in place ([ ] left out):")
        print("\n".join(checklist.lines(items, home=home)))
    if not items or not checklist.asks(sys.stdin.isatty(), sys.stdout.isatty(), dict(os.environ), options.yes,
                                       options.dry_run, options.sexp):
        return dataclasses.replace(options, without=without)
    portable = _platform()
    with portable.RawKeys() as keys:
        if keys.available:
            answered = checklist.with_keys(items, keys.read, lambda text: (sys.stdout.write(text), sys.stdout.flush()), home)
        else:
            answered = checklist.numbered(items, input, sys.stdout.write, home)
    if answered is None:
        return None
    *assistant_items, git_ignore = answered
    return dataclasses.replace(options, without=install.without_from_items(assistant_items),
                               global_gitignore=git_ignore.ticked)


def _package_origin():
    from importlib.metadata import PackageNotFoundError, distribution

    from wingbox import update

    in_docker = os.path.exists("/.dockerenv")
    try:
        direct_url = distribution("wingbox").read_text("direct_url.json")
    except PackageNotFoundError:
        # Running from a source checkout: the package is not installed.
        return update.FromLocal(os.path.normpath(os.path.join(_PACKAGE_DIR, os.pardir, os.pardir)), True)
    return update.package_origin(direct_url, in_docker)


def _update_command(rest: list[str]) -> int:
    from wingbox import install, update

    if any(argument in ("-h", "--help") for argument in rest):
        print(update.__doc__)
        return 0
    options = update.parse_arguments(rest)
    if isinstance(options, update.UsageError):
        print(f"[wingbox] update: {options.message}", file=sys.stderr)
        return 2
    home = str(Path.home())
    record = install.record_path(home)
    try:
        with open(record, "r", encoding="utf-8") as handle:
            installed = install.read_record(handle.read())
    except FileNotFoundError:
        installed = []
    python = sys.executable
    package_parent = os.path.dirname(_PACKAGE_DIR)
    launchers = update.running_launchers(sys.argv[0], os.name == "nt")
    detached = update.detached_options()
    environment = update.Environment(
        origin=_package_origin(),
        python=python,
        prefix=sys.prefix,
        installed_version=_version(),
        installed=installed,
        run=update.run_installer,
        new_version=lambda: update.read_new_version(python),
        refresh=lambda entry: update.refresh_installed(python, package_parent, entry),
        has_pip=update.has_pip(),
        upgrade=lambda command: update.upgrade_past_launcher(
            command, launchers, update.run_installer, lambda path: update.start_removal(python, path, detached)
        ),
    )
    facts = update.update(options, environment)
    warnings = update.old_layout_warnings(os.getcwd(), installed)
    if options.sexp:
        _print_facts(facts + warnings, True)
    else:
        _print_facts(facts, False)
        # On Windows the console must accept ANSI sequences too (virtual terminal processing).
        color = update.use_color(sys.stdout.isatty(), os.environ) and (os.name != "nt" or load_script("portable").ansi_colours(sys.stdout))
        for warning in warnings:
            print(update.warning_text(warning, color))
    return update.exit_status(facts)


def _add_command(rest: list[str]) -> int:
    """`wingbox add ...`: kept for scripts written for 0.12; it says there is nothing to add (wingbox/add.py)."""
    from wingbox import add
    from wingbox.facts import render_sexp

    if any(argument in ("-h", "--help") for argument in rest):
        print(add.USAGE)
        return 0
    options = add.parse_arguments(rest)
    listed = []
    if options.listing:
        registry = load_script("lang")
        listed = add.listed(registry.LANGUAGES, add.installed_version, registry.PIP_EXTRA_LANGUAGES)
    facts = listed + [add.NOTHING_TO_ADD]
    sys.stdout.write(render_sexp(facts) if options.sexp else add.render_text(facts))
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    """Run a command; a reader that closes the pipe (`| head`) ends it quietly."""
    if argv is None:
        # Started as `python -m wingbox`, the folder of the project being read is first on the module search
        # path. It comes off before a parser, a script or any other module is loaded: a file of the project
        # is read, never imported.
        sys.path[:] = without_starting_folder(sys.path, os.getcwd(), os.path.dirname(_PACKAGE_DIR))
    # A Windows console with a legacy code page must never stop a command on a character it cannot show.
    portable = _platform()
    portable.utf8_streams()
    try:
        return _run(argv)
    except portable.LinkRefused as error:
        # A write below .wingbox would have gone through a symbolic link (a repository may commit one): nothing
        # was written through it. Writers with an error path of their own report it there; this is for the rest
        # (a query whose refresh would write, the first build of the MCP server).
        print(f"[wingbox] ERROR: {error}", file=sys.stderr)
        return 1
    except BrokenPipeError:
        # Point stdout at the null device so the interpreter does not report the closed pipe at exit.
        try:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        except (OSError, ValueError):
            pass
        return 0


ARCH_USAGE = """usage: wingbox arch <subcommand> [options]

Subcommands:
  init [--root DIR] [--ratchet] [--policy closed|open] [--force] [--dry-run] [--format human|sexp|json]
       Infer formal `arch:` config from the graph and grandfather legacy violations into .wingbox/baseline.sexp.
  check [--root DIR] [--files PATH ...] [--diff [REF]] [--strict] [--format sexp|json|human] [--no-refresh]
       Check architecture rules against the graph (or fast in-memory overlay for --files / --diff).
  ratchet [--root DIR] [--shrink]
       Shrink .wingbox/baseline.sexp by removing resolved stale entries."""


def _arch_command(args: list[str], cwd: str) -> int:
    """Dispatch `wingbox arch init|check|ratchet`."""
    if not args or args[0] in ("-h", "--help", "help"):
        print(ARCH_USAGE)
        return 0

    sub, rest = args[0], args[1:]
    if any(a in ("-h", "--help") for a in rest):
        print(ARCH_USAGE)
        return 0

    load_script("architecture")
    from architecture import arch_engine

    # Resolve --root if given
    root_arg: Optional[str] = None
    i = 0
    while i < len(rest):
        if rest[i] == "--root" and i + 1 < len(rest):
            root_arg = os.path.normpath(os.path.join(cwd, rest[i + 1]))
            i += 2
            continue
        i += 1
    root = root_arg or _find_root(cwd) or cwd

    # Resolve output format
    fmt: Optional[str] = None
    for idx, tok in enumerate(rest):
        if tok == "--format" and idx + 1 < len(rest):
            fmt = rest[idx + 1]
        elif tok == "--json":
            fmt = "json"
        elif tok == "--sexp":
            fmt = "sexp"
        elif tok == "--human":
            fmt = "human"
    if fmt is not None and fmt not in ("json", "sexp", "human"):
        print(f"[wingbox arch] ERROR: unknown --format {fmt!r} (expected json, sexp, or human)", file=sys.stderr)
        return 3

    if sub == "init":
        ratchet = "--no-ratchet" not in rest
        force = "--force" in rest
        dry_run = "--dry-run" in rest
        policy = "auto"
        for idx, tok in enumerate(rest):
            if tok == "--policy" and idx + 1 < len(rest):
                policy = rest[idx + 1]
        if policy not in ("auto", "closed", "open"):
            print(f"[wingbox arch init] ERROR: unknown --policy {policy!r} (expected closed or open)", file=sys.stderr)
            return 3
        if "--no-refresh" not in rest:
            _refresh_before_query(["arch", "--root", root], cwd)
        result = arch_engine.init_arch_ratchet(
            root, ratchet=ratchet, policy=policy, force=force, dry_run=dry_run,
        )
        out_fmt = fmt or "human"
        if out_fmt == "json":
            print(arch_engine.format_arch_init_json(result))
        elif out_fmt == "sexp":
            print(arch_engine.format_arch_init_sexp(result))
        else:
            print(arch_engine.format_arch_init_human(result))
        return 0 if result.status == "ok" else 1

    if sub == "check":
        strict = "--strict" in rest
        no_refresh = "--no-refresh" in rest
        files: Optional[list[str]] = None
        diff_ref: Optional[str] = None
        idx = 0
        while idx < len(rest):
            tok = rest[idx]
            if tok == "--files":
                if files is None:
                    files = []
                idx += 1
                while idx < len(rest) and not rest[idx].startswith("-"):
                    files.append(rest[idx])
                    idx += 1
                continue
            if tok == "--diff":
                if idx + 1 < len(rest) and not rest[idx + 1].startswith("-"):
                    diff_ref = rest[idx + 1]
                    idx += 2
                else:
                    diff_ref = "HEAD"
                    idx += 1
                continue
            if tok in ("--root", "--format"):
                idx += 2
                continue
            idx += 1

        if files is None and diff_ref is None and not no_refresh:
            _refresh_before_query(["arch", *rest], cwd)

        result = arch_engine.check_arch(
            root, files=files, diff_ref=diff_ref, strict=strict,
        )
        out_fmt = fmt or "sexp"
        if out_fmt == "json":
            print(arch_engine.format_arch_check_json(result))
        elif out_fmt == "human":
            print(arch_engine.format_arch_check_human(result))
        else:
            print(arch_engine.format_arch_check_sexp(result))
        return result.exit_code

    if sub == "ratchet":
        if "--shrink" not in rest:
            print("[wingbox arch ratchet] ERROR: pass --shrink to prune resolved baseline entries", file=sys.stderr)
            return 2
        code, message = arch_engine.shrink_baseline(root)
        stream = sys.stdout if code == 0 else sys.stderr
        print(f"[wingbox arch ratchet] {message}", file=stream)
        return code

    print(f"[wingbox arch] ERROR: unknown subcommand {sub!r}\n{ARCH_USAGE}", file=sys.stderr)
    return 2


def _run(argv: Optional[list[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    if args[0] in ("-V", "--version", "version"):
        print(f"wingbox {_version()}")
        return 0

    cwd = os.getcwd()
    command, rest = args[0], args[1:]
    if command == "hook":
        from wingbox import hook

        return hook.main(rest)
    if command in ("install", "uninstall"):
        return _install_command(command, rest, cwd)
    if command == "update":
        return _update_command(rest)
    if command == "add":
        return _add_command(rest)
    if command == "build":
        if any(argument in ("-h", "--help") for argument in rest):
            print(BUILD_USAGE)
            return 0
        return _build(build_arguments(rest, cwd))
    if command == "open":
        return _open_command(rest, cwd)
    if command == "mcp":
        from wingbox import mcp_server

        return mcp_server.main(rest, cwd)
    if command == "init":
        return _init(rest, cwd)
    if command == "arch":
        return _arch_command(rest, cwd)
    if command in _ARCHITECTURE_COMMANDS:
        # They read the graph like the query commands: bring it up to date first, or say it is stale.
        _refresh_before_query([command, *rest], cwd)
        load_script("architecture")
        if command in _ANSWER_COMMANDS:
            return _answer_command(command, rest, cwd)
        return _ARCHITECTURE_COMMANDS[command](rest, cwd)
    if command == "infra":
        sys.argv = ["wingbox infra"] + absolutize_path_options(rest, cwd)
        load_script("build_infra_topology").main()
        return 0
    query = absolutize_path_options(args, cwd)
    stale = _refresh_before_query(query, cwd)
    return int(load_script("code_graph_search").main(query, graph_stale=stale))


_ARCHITECTURE_COMMANDS = {
    "advice": lambda rest, cwd: _advice_command(rest, cwd),
    "align": lambda rest, cwd: _align_command(rest, cwd),
    "compare": lambda rest, cwd: _compare_command(rest, cwd),
    "learn": lambda rest, cwd: _learn_command(rest, cwd),
    "place": lambda rest, cwd: _place_command(rest, cwd),
}


# The architecture commands that answer a question: S-expressions by default, --human, --json.
_ANSWER_COMMANDS = frozenset({"advice", "align", "compare", "place"})
_FORM_OPTIONS = ("--human", "--json", "--sexp")


def _answer_command(command: str, rest: list[str], cwd: str) -> int:
    """Run an architecture command that answers a question in the form asked: its facts (also with --sexp, as
    version 0.13 printed them), the text for people (--human) or the facts as one JSON object (--json)."""
    import contextlib
    import io

    asked = [option for option in _FORM_OPTIONS if option in rest]
    if len(asked) > 1:
        print(f"[wingbox] ERROR: {' and '.join(asked)} are two forms of one answer: give one", file=sys.stderr)
        return 2
    if asked != ["--json"]:
        return _ARCHITECTURE_COMMANDS[command](rest, cwd)
    fact_json = load_script("fact_json")
    lines = io.StringIO()
    with contextlib.redirect_stdout(lines):
        status = _ARCHITECTURE_COMMANDS[command](rest, cwd)
    document = {"facts": fact_json.facts_json(lines.getvalue())}
    print(fact_json.render(fact_json.with_error(document, ("failed", f"wingbox {command} exited {status}") if status else None)))
    return status


def _refresh_before_query(args: list[str], cwd: str) -> Optional[int]:
    """Bring the graph a query reads up to date (WINGBOX_AUTO_REFRESH=0: only say it is stale).

    Returns how many changed files the graph is known to miss (0 when it is up to date; at least 1 for a
    graph that is stale, also when its state could not be read and no file is counted), or None when that
    was not checked: a graph given with --map, no project, or a graph that was not built from this folder.
    `boundaries --strict` does not pass on a graph that misses changes."""
    if "--map" in args or args[0] in ("-h", "--help", "help"):
        return None
    from wingbox import freshness

    start = args[args.index("--root") + 1] if "--root" in args[:-1] else cwd
    root = freshness.find_project(start)
    if root is None:
        return None  # the query says there is no .wingbox/ and where it looked
    result = freshness.ensure_graph_fresh(root, freshness.refresh_wait())
    line = freshness.stale_line(result, root)
    if line:
        print(f"[wingbox] WARNING: {line}", file=sys.stderr)
    for skipped in freshness.skipped_notes(result, root).splitlines():
        print(f"[wingbox] NOTE: {skipped}", file=sys.stderr)
    stale = freshness.known_stale(result)
    return max(stale or 0, 1) if isinstance(result, freshness.Stale) else stale


if __name__ == "__main__":
    sys.exit(main())
