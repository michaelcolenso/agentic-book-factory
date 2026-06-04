from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import managing_editor


def sample_schema(tmp_path: Path):
    brief = tmp_path / "brief.md"
    ledger = tmp_path / "ledger.md"
    brief.write_text("# Brief\n", encoding="utf-8")
    ledger.write_text("# Ledger\n", encoding="utf-8")
    return {
        "project_name": "Demo",
        "global_word_target": 1000,
        "brief_path": str(brief),
        "ledger_path": str(ledger),
        "chapters": [
            {
                "id": "ch01",
                "title": "Start",
                "status": "pending",
                "target_words": 500,
                "core_promise": "Promise",
                "prerequisites": [],
                "key_beats": ["Beat one"],
                "required_assets": ["Asset one"],
                "artifacts": {
                    "research_file": str(tmp_path / "out" / "ch01_research.md"),
                    "draft_file": str(tmp_path / "out" / "ch01_draft.md"),
                    "final_file": str(tmp_path / "out" / "ch01_final.md"),
                    "summary_file": str(tmp_path / "out" / "ch01_summary.md"),
                },
            }
        ],
    }


def test_validate_schema_accepts_complete_schema(tmp_path):
    schema = sample_schema(tmp_path)

    assert managing_editor.validate_schema(schema) == []


def test_validate_schema_rejects_unknown_prerequisite(tmp_path):
    schema = sample_schema(tmp_path)
    schema["chapters"][0]["prerequisites"] = ["missing"]

    errors = managing_editor.validate_schema(schema)

    assert "Chapter ch01 references unknown prerequisite missing" in errors


def test_run_workflow_writes_artifacts_and_locks_chapter(tmp_path, monkeypatch):
    schema = sample_schema(tmp_path)
    monkeypatch.chdir(tmp_path)
    Path("prompts").mkdir()
    for role in managing_editor.PROMPT_PATHS:
        Path("prompts", f"{role}.md").write_text(f"# {role}\n", encoding="utf-8")
    monkeypatch.setattr(managing_editor, "SCHEMA_PATH", tmp_path / "skeleton_schema.yaml")
    monkeypatch.setattr(
        managing_editor,
        "PROMPT_PATHS",
        {role: Path("prompts") / f"{role}.md" for role in ("scout", "drafter", "editor")},
    )

    managing_editor.save_schema(schema, managing_editor.SCHEMA_PATH)
    managing_editor.advance_chapter(schema["chapters"][0], schema, "locked")

    chapter = schema["chapters"][0]
    assert chapter["status"] == "locked"
    assert Path(chapter["artifacts"]["research_file"]).exists()
    assert Path(chapter["artifacts"]["draft_file"]).exists()
    assert Path(chapter["artifacts"]["final_file"]).exists()
    assert Path(chapter["artifacts"]["summary_file"]).exists()
    assert "TODO: Add continuity decisions" in Path(schema["ledger_path"]).read_text(encoding="utf-8")
