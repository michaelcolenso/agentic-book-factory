# /// script
# requires-python = ">=3.10"
# dependencies = [
#     "pyyaml",
# ]
# ///

"""Artifact-driven manager for the Agentic Book Factory workflow.

The manager does not call an LLM by itself. Instead, it validates the project
schema, creates phase-specific artifacts that are ready for Scout/Drafter/Editor
handoffs, advances chapter status, and compiles locked chapters into a manuscript.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

import yaml


SCHEMA_PATH = Path("skeleton_schema.yaml")
PROMPT_PATHS = {
    "scout": Path("prompts/scout.md"),
    "drafter": Path("prompts/drafter.md"),
    "editor": Path("prompts/editor.md"),
}
VALID_STATUSES = ("pending", "researched", "drafted", "edited", "locked")
REQUIRED_ARTIFACTS = ("research_file", "draft_file", "final_file", "summary_file")
PHASE_ORDER = ("researched", "drafted", "locked")


class WorkflowError(RuntimeError):
    """Raised when project configuration or workflow state is invalid."""


def load_schema(path: Path = SCHEMA_PATH) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        schema = yaml.safe_load(handle)
    if not isinstance(schema, dict):
        raise WorkflowError(f"Schema at {path} must be a YAML mapping.")
    return schema


def save_schema(schema: dict[str, Any], path: Path = SCHEMA_PATH) -> None:
    with path.open("w", encoding="utf-8") as handle:
        yaml.safe_dump(schema, handle, sort_keys=False)


def read_text(path: str | Path) -> str:
    return Path(path).read_text(encoding="utf-8")


def write_text(path: str | Path, content: str) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")


def append_text(path: str | Path, content: str) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as handle:
        handle.write(content)


def validate_schema(schema: dict[str, Any], *, base_dir: Path = Path(".")) -> list[str]:
    errors: list[str] = []

    for key in ("project_name", "global_word_target", "brief_path", "ledger_path", "chapters"):
        if key not in schema:
            errors.append(f"Missing required top-level key: {key}")

    for path_key in ("brief_path", "ledger_path"):
        if path_key in schema and not (base_dir / schema[path_key]).exists():
            errors.append(f"{path_key} does not exist: {schema[path_key]}")

    chapters = schema.get("chapters")
    if not isinstance(chapters, list) or not chapters:
        errors.append("chapters must be a non-empty list")
        return errors

    seen_ids: set[str] = set()
    chapter_ids: set[str] = set()
    for index, chapter in enumerate(chapters, start=1):
        if not isinstance(chapter, dict):
            errors.append(f"Chapter {index} must be a mapping")
            continue
        chapter_id = chapter.get("id")
        if not chapter_id:
            errors.append(f"Chapter {index} is missing id")
        elif chapter_id in seen_ids:
            errors.append(f"Duplicate chapter id: {chapter_id}")
        else:
            seen_ids.add(chapter_id)
            chapter_ids.add(chapter_id)

        status = chapter.get("status")
        if status not in VALID_STATUSES:
            errors.append(
                f"Chapter {chapter_id or index} has invalid status {status!r}; "
                f"expected one of {', '.join(VALID_STATUSES)}"
            )

        for key in ("title", "target_words", "core_promise", "key_beats", "required_assets", "artifacts"):
            if key not in chapter:
                errors.append(f"Chapter {chapter_id or index} is missing {key}")

        artifacts = chapter.get("artifacts", {})
        if not isinstance(artifacts, dict):
            errors.append(f"Chapter {chapter_id or index} artifacts must be a mapping")
        else:
            for artifact_key in REQUIRED_ARTIFACTS:
                if artifact_key not in artifacts:
                    errors.append(f"Chapter {chapter_id or index} is missing artifact {artifact_key}")

    for chapter in chapters:
        if not isinstance(chapter, dict):
            continue
        chapter_id = chapter.get("id", "<unknown>")
        for prereq_id in chapter.get("prerequisites", []) or []:
            if prereq_id not in chapter_ids:
                errors.append(f"Chapter {chapter_id} references unknown prerequisite {prereq_id}")

    return errors


def format_chapter_skeleton(chapter: dict[str, Any]) -> str:
    beats = "\n".join(f"- {beat}" for beat in chapter.get("key_beats", [])) or "- None supplied"
    assets = "\n".join(f"- {asset}" for asset in chapter.get("required_assets", [])) or "- None supplied"
    prereqs = ", ".join(chapter.get("prerequisites", []) or []) or "None"
    return (
        f"# Chapter Skeleton: {chapter.get('id')} — {chapter.get('title')}\n\n"
        f"- Status: {chapter.get('status')}\n"
        f"- Target words: {chapter.get('target_words')}\n"
        f"- Core promise: {chapter.get('core_promise')}\n"
        f"- Prerequisites: {prereqs}\n\n"
        f"## Key Beats\n{beats}\n\n"
        f"## Required Assets\n{assets}\n"
    )


def build_agent_packet(role: str, schema: dict[str, Any], chapter: dict[str, Any], extra_sections: dict[str, str] | None = None) -> str:
    prompt = read_text(PROMPT_PATHS[role])
    brief = read_text(schema["brief_path"])
    ledger = read_text(schema["ledger_path"])
    sections = {
        "Agent Prompt": prompt,
        "Immutable Brief": brief,
        "Decision Ledger": ledger,
        "Chapter Skeleton": format_chapter_skeleton(chapter),
    }
    if extra_sections:
        sections.update(extra_sections)

    body = "\n\n".join(f"## {title}\n\n{content.strip()}" for title, content in sections.items())
    return f"# {role.title()} Handoff Packet for {chapter['id']}\n\n{body}\n"


def prerequisites_locked(chapter: dict[str, Any], chapters: list[dict[str, Any]]) -> bool:
    chapters_by_id = {item["id"]: item for item in chapters}
    return all(chapters_by_id.get(prereq_id, {}).get("status") == "locked" for prereq_id in chapter.get("prerequisites", []) or [])


def find_chapter(schema: dict[str, Any], chapter_id: str) -> dict[str, Any]:
    for chapter in schema.get("chapters", []):
        if chapter.get("id") == chapter_id:
            return chapter
    raise WorkflowError(f"Unknown chapter id: {chapter_id}")


def next_unlocked_chapter(schema: dict[str, Any]) -> dict[str, Any] | None:
    chapters = schema.get("chapters", [])
    for chapter in chapters:
        if chapter.get("status") != "locked" and prerequisites_locked(chapter, chapters):
            return chapter
    return None


def run_scout(chapter: dict[str, Any], schema: dict[str, Any]) -> None:
    asset_checklist = "\n".join(f"- [ ] {asset}" for asset in chapter.get("required_assets", [])) or "- [ ] No required assets supplied"
    beat_sections = "\n\n".join(
        f"## Beat: {beat}\n\n- Factual backing:\n- Quotes/data:\n- Risks or gaps:"
        for beat in chapter.get("key_beats", [])
    )
    packet = build_agent_packet(
        "scout",
        schema,
        chapter,
        {
            "Scout Workspace": (
                "Use this section to replace placeholders with verified research. "
                "Leave `[MISSING ASSET]` beside anything that cannot be verified.\n\n"
                f"## Asset Checklist\n{asset_checklist}\n\n{beat_sections}\n\n## Handoff Notes\n"
            )
        },
    )
    write_text(chapter["artifacts"]["research_file"], packet)


def run_drafter(chapter: dict[str, Any], schema: dict[str, Any]) -> None:
    research = read_text(chapter["artifacts"]["research_file"])
    previous_summary = latest_prerequisite_summary(chapter, schema)
    draft_sections = []
    previous_beats = ""
    for beat in chapter.get("key_beats", []):
        packet = build_agent_packet(
            "drafter",
            schema,
            chapter,
            {
                "Preceding Chapter Summary": previous_summary,
                "Research Document": research,
                "Current Beat": beat,
                "Previous Beats' Draft": previous_beats or "None yet.",
                "Draft Workspace": "Replace this handoff packet with prose for the current beat.",
            },
        )
        section = f"# Draft Beat: {beat}\n\n{packet}"
        draft_sections.append(section)
        previous_beats = "\n\n".join(draft_sections)
    write_text(chapter["artifacts"]["draft_file"], "\n\n---\n\n".join(draft_sections))


def run_editor(chapter: dict[str, Any], schema: dict[str, Any]) -> None:
    draft = read_text(chapter["artifacts"]["draft_file"])
    packet = build_agent_packet(
        "editor",
        schema,
        chapter,
        {
            "Raw Draft": draft,
            "Editor Workspace": (
                "Replace the tagged placeholders below with the Continuity Editor output.\n\n"
                "<summary>\nTODO: 200-word chapter summary.\n</summary>\n\n"
                "<ledger_updates>\n- TODO: Add new locked decisions, or leave empty.\n</ledger_updates>\n\n"
                "<final_text>\nTODO: Final polished chapter text.\n</final_text>"
            ),
        },
    )
    write_text(chapter["artifacts"]["final_file"], packet)
    write_text(
        chapter["artifacts"]["summary_file"],
        f"# Summary for {chapter['id']}\n\nTODO: Replace with the Continuity Editor's 200-word summary.\n",
    )
    append_ledger_placeholder(schema["ledger_path"], chapter)


def append_ledger_placeholder(ledger_path: str, chapter: dict[str, Any]) -> None:
    ledger = read_text(ledger_path)
    heading = f"### {chapter['title']} ({chapter['id']})"
    if heading in ledger:
        return
    append_text(
        ledger_path,
        f"\n\n{heading}\n- TODO: Add continuity decisions established while editing {chapter['id']}.\n",
    )


def latest_prerequisite_summary(chapter: dict[str, Any], schema: dict[str, Any]) -> str:
    summaries: list[str] = []
    for prereq_id in chapter.get("prerequisites", []) or []:
        prereq = find_chapter(schema, prereq_id)
        summary_path = prereq.get("artifacts", {}).get("summary_file")
        if summary_path and Path(summary_path).exists():
            summaries.append(read_text(summary_path))
    return "\n\n".join(summaries) if summaries else "No prerequisite summary supplied."


def advance_chapter(chapter: dict[str, Any], schema: dict[str, Any], until: str) -> None:
    chapters = schema.get("chapters", [])
    if not prerequisites_locked(chapter, chapters):
        raise WorkflowError(f"Chapter {chapter['id']} has unlocked prerequisites: {chapter.get('prerequisites', [])}")

    while chapter.get("status") != until and chapter.get("status") != "locked":
        status = chapter.get("status")
        if status == "pending":
            print(f"Running Scout for {chapter['id']}...")
            run_scout(chapter, schema)
            chapter["status"] = "researched"
        elif status == "researched":
            print(f"Running Drafter for {chapter['id']}...")
            run_drafter(chapter, schema)
            chapter["status"] = "drafted"
        elif status in {"drafted", "edited"}:
            print(f"Running Continuity Editor for {chapter['id']}...")
            run_editor(chapter, schema)
            chapter["status"] = "locked"
        else:
            raise WorkflowError(f"Cannot advance {chapter['id']} from status {status!r}")

        save_schema(schema)

    print(f"{chapter['id']} status: {chapter['status']}")


def compile_manuscript(schema: dict[str, Any], output_path: Path) -> None:
    chapters = schema.get("chapters", [])
    missing = [chapter["id"] for chapter in chapters if chapter.get("status") != "locked"]
    if missing:
        raise WorkflowError(f"Cannot compile until all chapters are locked. Still open: {', '.join(missing)}")

    manuscript_parts = [f"# {schema.get('project_name', 'Untitled Manuscript')}\n"]
    for chapter in chapters:
        final_path = Path(chapter["artifacts"]["final_file"])
        if not final_path.exists():
            raise WorkflowError(f"Locked chapter {chapter['id']} is missing final file: {final_path}")
        manuscript_parts.append(read_text(final_path))

    write_text(output_path, "\n\n".join(manuscript_parts))
    print(f"Compiled manuscript written to {output_path}")


def print_status(schema: dict[str, Any]) -> None:
    for chapter in schema.get("chapters", []):
        print(f"{chapter['id']}: {chapter['status']} — {chapter['title']}")


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Manage the Agentic Book Factory artifact workflow.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("validate", help="Validate schema, prompts, brief, ledger, and chapter metadata.")
    subparsers.add_parser("status", help="Print chapter status lines.")

    run_parser = subparsers.add_parser("run", help="Advance one chapter through the artifact workflow.")
    run_parser.add_argument("--chapter", help="Chapter id to advance. Defaults to the next eligible unlocked chapter.")
    run_parser.add_argument(
        "--until",
        choices=PHASE_ORDER,
        default="locked",
        help="Stop after this chapter status is reached. Default: locked.",
    )

    compile_parser = subparsers.add_parser("compile", help="Compile locked final chapter files into one manuscript.")
    compile_parser.add_argument("--output", default="output/manuscript.md", help="Compiled manuscript path.")

    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv or sys.argv[1:])
    schema = load_schema()

    errors = validate_schema(schema)
    for role, prompt_path in PROMPT_PATHS.items():
        if not prompt_path.exists():
            errors.append(f"Missing {role} prompt: {prompt_path}")
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1

    if args.command == "validate":
        print("Schema and workflow files are valid.")
        return 0

    if args.command == "status":
        print_status(schema)
        return 0

    if args.command == "run":
        chapter = find_chapter(schema, args.chapter) if args.chapter else next_unlocked_chapter(schema)
        if chapter is None:
            print("No eligible unlocked chapters found.")
            return 0
        advance_chapter(chapter, schema, args.until)
        return 0

    if args.command == "compile":
        compile_manuscript(schema, Path(args.output))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
