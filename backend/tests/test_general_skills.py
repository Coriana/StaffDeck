import base64
import os
import subprocess
import sys
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from fastapi import HTTPException
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from app.agents.branching import ensure_open_gallery_binding
from app.api.general_skills import (
    archive_general_skill,
    delete_general_skill,
    get_general_skill,
    import_clawhub_skill,
    import_general_skill,
    import_general_skill_package,
    list_general_skills,
    publish_general_skill,
    publish_general_skill_to_gallery,
    run_general_skill,
    run_general_skill_stream,
)
from app.db.models import (
    AgentEvent,
    AgentProfile,
    AgentResourceBinding,
    ChatSession,
    GeneralSkill,
    Message,
    ModelConfig,
    Skill,
    Tenant,
    User,
)
from app.general_skills.runner import (
    GeneralSkillReader,
    GeneralSkillRunner,
    GeneralSkillSelector,
    _normalize_declared_artifacts,
)
from app.general_skills.schema import (
    GeneralSkillClawHubImportRequest,
    GeneralSkillImportRequest,
    GeneralSkillPackageUploadRequest,
    GeneralSkillRunRequest,
    GeneralSkillRunResponse,
)
from app.llm import LLMClient, LLMError
from app.security.auth import hash_password
from app.security.encryption import encrypt_secret
from app.session.session_schema import ChatTurnResponse

WEATHER_SKILL_MD = """# City weather lookup

python weather.py -json -today <Area name>
"""


@pytest.fixture(scope="module", autouse=True)
def _reviewed_srt_runtime(tmp_path_factory):
    if os.environ.get("STAFFDECK_SRT_RUNTIME", "").strip():
        yield
        return
    repo_root = Path(__file__).resolve().parents[2]
    runtime = repo_root / "packaging" / "sandbox_runtime"
    node = runtime / "bin" / ("node.exe" if sys.platform == "win32" else "node")
    cli = runtime / "node_modules/@anthropic-ai/sandbox-runtime/dist/cli.js"
    if not node.is_file() or not cli.is_file():
        runtime = tmp_path_factory.mktemp("reviewed-srt")
        subprocess.run(
            [
                sys.executable,
                str(repo_root / "packaging" / "fetch_sandbox_runtime.py"),
                str(runtime),
            ],
            check=True,
        )
    os.environ["STAFFDECK_SRT_RUNTIME"] = str(runtime)
    try:
        yield
    finally:
        os.environ.pop("STAFFDECK_SRT_RUNTIME", None)


def test_runner_accepts_only_explicit_artifact_manifest_files(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    artifact_dir = workspace / "general_skill_test" / "artifacts"
    artifact_dir.mkdir(parents=True)
    (artifact_dir / "final.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    (artifact_dir / "cache.tmp").write_text("internal", encoding="utf-8")
    structured = {
        "success": True,
        "artifacts": [
            {"path": "final.csv", "display_name": "Result.csv"},
            {"path": "../outside.txt"},
        ],
    }

    _normalize_declared_artifacts(
        structured,
        artifact_root=artifact_dir,
        workspace_root=workspace,
    )

    assert structured["artifacts"] == [
        {
            "path": "general_skill_test/artifacts/final.csv",
            "display_name": "Result.csv",
        }
    ]
    assert [item["path"] for item in structured["artifact_errors"]] == ["../outside.txt"]
    assert all(item["path"] != "cache.tmp" for item in structured["artifacts"])


def test_capability_selector_allows_general_skill_and_knowledge_together(monkeypatch) -> None:
    monkeypatch.setattr(LLMClient, "__init__", lambda self, model_config: None)
    monkeypatch.setattr(
        LLMClient,
        "generate_json",
        lambda self, system_prompt, payload: {
            "use_general_skill": True,
            "selected_slug": "weather-lookup",
            "use_knowledge": True,
            "knowledge_query": "What are the requirements for weather risk in internal travel regulations",
            "confidence": 0.93,
            "reason": "A common response is needed for weather capacity and internal travel regulations.",
        },
    )
    skill = GeneralSkill(
        tenant_id="tenant_demo",
        slug="weather-lookup",
        name="City weather",
        skill_markdown=WEATHER_SKILL_MD,
        status="published",
    )

    decision = GeneralSkillSelector().decide(
        "Advice in relation to weather and corporate norms", [skill], SimpleNamespace()
    )

    assert decision.use_general_skill is True
    assert decision.selected_slug == "weather-lookup"
    assert decision.use_knowledge is True
    assert decision.knowledge_query == "What are the requirements for weather risk in internal travel regulations"


def test_capability_selector_still_checks_knowledge_without_general_skills(monkeypatch) -> None:
    received: dict[str, object] = {}
    monkeypatch.setattr(LLMClient, "__init__", lambda self, model_config: None)

    def fake_generate_json(self, system_prompt, payload):  # noqa: ANN001
        received.update(payload)
        return {
            "use_general_skill": False,
            "selected_slug": None,
            "use_knowledge": True,
            "knowledge_query": "Requirements for approval of staff claims",
            "confidence": 0.88,
            "reason": "Answers rely on enterprise documents.",
        }

    monkeypatch.setattr(LLMClient, "generate_json", fake_generate_json)

    decision = GeneralSkillSelector().decide("How can I claim this expense?", [], SimpleNamespace())

    assert received["general_skills"] == []
    assert decision.use_general_skill is False
    assert decision.use_knowledge is True
    assert decision.knowledge_query == "Requirements for approval of staff claims"


def test_general_skill_reader_does_not_generate_runner_code(monkeypatch) -> None:
    monkeypatch.setattr(LLMClient, "__init__", lambda self, model_config: None)

    def fake_generate_json(self, system_prompt, payload):  # noqa: ANN001
        instructions = payload["_agent_stage"]["instructions"]
        assert "Explain a skill in English without executing it" in instructions
        return {
            "reply": "This skill checks the weather without changing business data.",
            "summary": "Check the weather",
            "inputs": ["Urban"],
            "side_effects": [],
        }

    monkeypatch.setattr(LLMClient, "generate_json", fake_generate_json)
    skill = GeneralSkill(
        tenant_id="tenant_demo",
        slug="weather-lookup",
        name="City weather",
        description="Look up current weather by city",
        skill_markdown=WEATHER_SKILL_MD,
        status="published",
    )

    response = GeneralSkillReader().read(skill, "Describe this skill", SimpleNamespace())

    assert response.operation == "read"
    assert response.generated_code == ""
    assert response.structured_result["operation"] == "read"
    assert any(item["phase"] == "read_created" for item in response.execution_trace)


def test_general_skill_reader_returns_structured_failure(monkeypatch) -> None:
    monkeypatch.setattr(LLMClient, "__init__", lambda self, model_config: None)
    monkeypatch.setattr(
        LLMClient,
        "generate_json",
        lambda self, system_prompt, payload: (_ for _ in ()).throw(LLMError("model unavailable")),
    )
    skill = GeneralSkill(
        tenant_id="tenant_demo",
        slug="weather-lookup",
        name="City weather",
        skill_markdown=WEATHER_SKILL_MD,
        status="published",
    )

    response = GeneralSkillReader().read(skill, "Describe this skill", SimpleNamespace())

    assert response.operation == "read"
    assert response.structured_result == {
        "success": False,
        "operation": "read",
        "error": "skill_read_failed",
        "message": "model unavailable",
    }
    assert any(item["phase"] == "read_failed" for item in response.execution_trace)


def _admin_user() -> User:
    return User(
        id="user_admin",
        tenant_id="tenant_demo",
        username="admin",
        role="admin",
        password_hash="test",
    )


def test_import_general_skill_uses_user_supplied_metadata() -> None:
    with _test_session() as db:
        _seed_minimal_tenant(db)
        db.add(
            AgentProfile(
                id="agent_overall", tenant_id="tenant_demo", name="Shared resources", is_overall=True
            )
        )
        db.commit()

        first = import_general_skill(
            GeneralSkillImportRequest(
                tenant_id="tenant_demo",
                name="Custom weather skill",
                slug="weather-lookup",
                description="Custom description",
                homepage="https://example.com/weather",
                markdown=WEATHER_SKILL_MD,
            ),
            db,
            _admin_user(),
        )
        second = import_general_skill(
            GeneralSkillImportRequest(
                tenant_id="tenant_demo",
                name="Renamed weather skill",
                slug="weather-lookup",
                description="Revised description",
                homepage="https://example.com/weather-cn",
                original_slug="weather-lookup",
                markdown=WEATHER_SKILL_MD.replace("City weather lookup", "Weather demo"),
            ),
            db,
            _admin_user(),
        )

        rows = list_general_skills("tenant_demo", db)
        assert first.id == second.id
        assert len(rows) == 1
        assert rows[0].slug == "weather-lookup"
        assert rows[0].name == "Renamed weather skill"
        assert rows[0].description == "Revised description"
        assert rows[0].homepage == "https://example.com/weather-cn"
        assert rows[0].skill_markdown.startswith("# Weather demo")

        try:
            import_general_skill(
                GeneralSkillImportRequest(
                    tenant_id="tenant_demo",
                    name="Illegally altered slug",
                    slug="weather-cn",
                    original_slug="weather-lookup",
                    markdown=WEATHER_SKILL_MD,
                ),
                db,
                _admin_user(),
            )
            assert False, "expected general skill slug update to fail"
        except HTTPException as exc:
            assert exc.status_code == 400
            assert exc.detail == "General skill slug cannot be modified"


def test_import_general_skill_without_original_slug_does_not_overwrite_existing() -> None:
    with _test_session() as db:
        _seed_minimal_tenant(db)
        db.add(
            AgentProfile(
                id="agent_overall", tenant_id="tenant_demo", name="Shared resources", is_overall=True
            )
        )
        db.commit()

        first = import_general_skill(
            GeneralSkillImportRequest(
                tenant_id="tenant_demo",
                name="Existing weather skill",
                slug="weather-lookup",
                markdown=WEATHER_SKILL_MD,
            ),
            db,
            _admin_user(),
        )

        try:
            import_general_skill(
                GeneralSkillImportRequest(
                    tenant_id="tenant_demo",
                    name="New weather import",
                    slug="weather-lookup",
                    markdown="# New content",
                ),
                db,
                _admin_user(),
            )
        except HTTPException as error:
            assert error.status_code == 409
        else:
            raise AssertionError("expected slug conflict")

        rows = list_general_skills("tenant_demo", db)
        assert len(rows) == 1
        assert rows[0].id == first.id
        assert rows[0].name == "Existing weather skill"
        assert rows[0].skill_markdown == WEATHER_SKILL_MD.strip()


def test_deleted_open_gallery_general_skill_binding_is_not_restored_by_ensure() -> None:
    with _test_session() as db:
        _seed_minimal_tenant(db)
        db.add(
            AgentProfile(
                id="agent_overall", tenant_id="tenant_demo", name="Shared resources", is_overall=True
            )
        )
        db.commit()

        imported = import_general_skill(
            GeneralSkillImportRequest(
                tenant_id="tenant_demo",
                name="Weather skills",
                slug="weather-lookup",
                markdown=WEATHER_SKILL_MD,
            ),
            db,
            _admin_user(),
        )

        deleted = delete_general_skill(
            imported.slug,
            "tenant_demo",
            db,
            agent_id="agent_overall",
            current_user=_admin_user(),
        )
        assert deleted == {"status": "hidden", "slug": "weather-lookup"}

        ensure_open_gallery_binding(db, "tenant_demo", "general_skill", imported.id, "active")
        db.commit()

        binding = db.exec(
            select(AgentResourceBinding).where(
                AgentResourceBinding.tenant_id == "tenant_demo",
                AgentResourceBinding.agent_id == "agent_overall",
                AgentResourceBinding.resource_type == "general_skill",
                AgentResourceBinding.resource_id == imported.id,
            )
        ).one()
        assert binding.status == "deleted"
        assert list_general_skills("tenant_demo", db) == []


def test_reimport_restores_deleted_private_skill_binding() -> None:
    with _test_session() as db:
        _seed_minimal_tenant(db)
        db.add(
            AgentProfile(
                id="agent_overall", tenant_id="tenant_demo", name="Shared resources", is_overall=True
            )
        )
        db.add(
            AgentProfile(
                id="agent_branch", tenant_id="tenant_demo", name="R&D Employee", is_overall=False
            )
        )
        db.commit()

        imported = import_general_skill(
            GeneralSkillImportRequest(
                tenant_id="tenant_demo",
                agent_id="agent_branch",
                name="Weather skills",
                slug="weather-lookup",
                markdown=WEATHER_SKILL_MD,
            ),
            db,
            _admin_user(),
        )
        delete_general_skill(
            imported.slug,
            "tenant_demo",
            db,
            agent_id="agent_branch",
            current_user=_admin_user(),
        )

        restored = import_general_skill(
            GeneralSkillImportRequest(
                tenant_id="tenant_demo",
                agent_id="agent_branch",
                name="Updated weather skills",
                slug="weather-lookup",
                markdown=WEATHER_SKILL_MD.replace("City weather lookup", "Updated Weather Tool"),
            ),
            db,
            _admin_user(),
        )

        assert restored.id == imported.id
        assert restored.slug == "weather-lookup"
        assert restored.name == "Updated weather skills"
        assert [
            row.id for row in list_general_skills("tenant_demo", db, agent_id="agent_branch")
        ] == [imported.id]


def test_private_skill_can_be_published_to_open_gallery() -> None:
    with _test_session() as db:
        _seed_minimal_tenant(db)
        db.add(
            AgentProfile(
                id="agent_overall", tenant_id="tenant_demo", name="Shared resources", is_overall=True
            )
        )
        db.add(
            AgentProfile(
                id="agent_branch", tenant_id="tenant_demo", name="R&D Employee", is_overall=False
            )
        )
        db.commit()

        imported = import_general_skill(
            GeneralSkillImportRequest(
                tenant_id="tenant_demo",
                agent_id="agent_branch",
                name="Weather skills",
                slug="weather-lookup",
                markdown=WEATHER_SKILL_MD,
            ),
            db,
            _admin_user(),
        )
        published = publish_general_skill_to_gallery(
            imported.slug,
            "tenant_demo",
            "agent_branch",
            db,
            _admin_user(),
        )

        assert published.id == imported.id
        assert list_general_skills("tenant_demo", db) == [published]
        binding = db.exec(
            select(AgentResourceBinding).where(
                AgentResourceBinding.tenant_id == "tenant_demo",
                AgentResourceBinding.agent_id == "agent_overall",
                AgentResourceBinding.resource_type == "general_skill",
                AgentResourceBinding.resource_id == imported.id,
            )
        ).one()
        assert binding.status == "active"


def test_import_general_skill_folder_reads_skill_md_metadata() -> None:
    with _test_session() as db:
        _seed_minimal_tenant(db)

        row = import_general_skill(
            GeneralSkillImportRequest(
                tenant_id="tenant_demo",
                files=[
                    {
                        "path": "weather-bundle/SKILL.md",
                        "content": (
                            "---\n"
                            "name: City weather\n"
                            "slug: weather-lookup\n"
                            "description: Read weather data from a skill package\n"
                            "homepage: https://example.com/weather\n"
                            "---\n\n"
                            "# Description of use\n"
                            "Read data/cities.json to answer the query.\n"
                        ),
                    },
                    {
                        "path": "weather-bundle/data/cities.json",
                        "content": '{"Beijing": "101010100"}',
                    },
                ],
            ),
            db,
            _admin_user(),
        )

        assert row.name == "City weather"
        assert row.slug == "weather-lookup"
        assert row.description == "Read weather data from a skill package"
        assert row.homepage == "https://example.com/weather"
        assert row.metadata["name"] == "City weather"
        assert [file.path for file in row.skill_files] == ["SKILL.md", "data/cities.json"]
        assert row.skill_markdown.startswith("---\nname: City weather")


def test_import_general_skill_rejects_missing_reference_files() -> None:
    with _test_session() as db:
        _seed_minimal_tenant(db)

        with pytest.raises(HTTPException) as exc_info:
            import_general_skill(
                GeneralSkillImportRequest(
                    tenant_id="tenant_demo",
                    name="WeCom calendar",
                    slug="wecom-calendar",
                    markdown=(
                        "# WeCom calendar\n\n"
                        "Read references/wecomcli-calendar-meeting-room.md before running.\n"
                    ),
                ),
                db,
                _admin_user(),
            )

        assert exc_info.value.status_code == 400
        assert "references/wecomcli-calendar-meeting-room.md" in str(exc_info.value.detail)


def test_markdown_only_update_preserves_existing_skill_package_files() -> None:
    with _test_session() as db:
        _seed_minimal_tenant(db)
        created = import_general_skill(
            GeneralSkillImportRequest(
                tenant_id="tenant_demo",
                name="WeCom calendar",
                slug="wecom-calendar",
                files=[
                    {
                        "path": "SKILL.md",
                        "content": (
                            "# WeCom calendar\n\n"
                            "Read references/wecomcli-calendar-meeting-room.md.\n"
                        ),
                    },
                    {
                        "path": "references/wecomcli-calendar-meeting-room.md",
                        "content": "# Queries on the conference room schedule\n",
                    },
                ],
            ),
            db,
            _admin_user(),
        )

        updated = import_general_skill(
            GeneralSkillImportRequest(
                tenant_id="tenant_demo",
                name="WeCom calendar",
                slug=created.slug,
                original_slug=created.slug,
                markdown=(
                    "# WeCom calendar (Update)\n\n"
                    "Read references/wecomcli-calendar-meeting-room.md.\n"
                ),
            ),
            db,
            _admin_user(),
        )

        assert updated.id == created.id
        assert [file.path for file in updated.skill_files] == [
            "SKILL.md",
            "references/wecomcli-calendar-meeting-room.md",
        ]
        assert updated.skill_files[1].content == "# Queries on the conference room schedule\n"


def test_import_general_skill_persists_empty_directories_across_updates() -> None:
    with _test_session() as db:
        _seed_minimal_tenant(db)

        created = import_general_skill(
            GeneralSkillImportRequest(
                tenant_id="tenant_demo",
                name="Directory skills",
                slug="directory-skill",
                files=[{"path": "SKILL.md", "content": "# Directory skills\n"}],
                directories=["references", "references/drafts", "empty"],
            ),
            db,
            _admin_user(),
        )

        assert created.skill_directories == ["references", "references/drafts", "empty"]
        stored = db.get(GeneralSkill, created.id)
        assert stored is not None
        assert stored.metadata_json["skill_directories"] == [
            "references",
            "references/drafts",
            "empty",
        ]

        updated = import_general_skill(
            GeneralSkillImportRequest(
                tenant_id="tenant_demo",
                name="Directory skills",
                slug="directory-skill",
                original_slug="directory-skill",
                files=[{"path": "SKILL.md", "content": "# Updated Directory Skills\n"}],
            ),
            db,
            _admin_user(),
        )

        assert updated.skill_directories == created.skill_directories


def test_import_clawhub_skill_reads_zip_package_without_overwriting(monkeypatch) -> None:
    package = BytesIO()
    with ZipFile(package, "w") as archive:
        archive.writestr(
            "skill-pack-main/weather/SKILL.md",
            "---\nname: Weather pack\nslug: weather-pack\n---\n\n# Weather pack\n",
        )
        archive.writestr("skill-pack-main/weather/scripts/run.py", "print('ok')\n")
        archive.writestr("skill-pack-main/weather/data/cities.json", '{"Beijing": "101010100"}')

    def fake_download(url: str):  # noqa: ANN001
        assert url == "https://example.com/weather.zip"
        return package.getvalue(), "application/zip"

    monkeypatch.setattr("app.api.general_skills._download_url", fake_download)

    with _test_session() as db:
        _seed_minimal_tenant(db)
        first = import_clawhub_skill(
            GeneralSkillClawHubImportRequest(
                tenant_id="tenant_demo", source="https://example.com/weather.zip"
            ),
            db,
            _admin_user(),
        )
        second = import_clawhub_skill(
            GeneralSkillClawHubImportRequest(
                tenant_id="tenant_demo", source="https://example.com/weather.zip"
            ),
            db,
            _admin_user(),
        )

        assert first.slug == "weather-pack"
        assert second.slug == "weather-pack-2"
        assert [file.path for file in first.skill_files] == [
            "SKILL.md",
            "scripts/run.py",
            "data/cities.json",
        ]
        assert first.skill_markdown.startswith("---\nname: Weather pack")


def test_import_general_skill_package_upload_keeps_full_zip_folder() -> None:
    package = BytesIO()
    with ZipFile(package, "w") as archive:
        archive.writestr(
            "nuwa-skill-main/skill/SKILL.md",
            "---\nname: Nuwa Skill\nslug: nuwa-skill\n---\n\n# Nuwa Skill\n",
        )
        archive.writestr("nuwa-skill-main/skill/scripts/run.py", "print('nuwa')\n")
        archive.writestr("nuwa-skill-main/skill/assets/config.json", '{"mode":"demo"}')

    with _test_session() as db:
        _seed_minimal_tenant(db)
        row = import_general_skill_package(
            GeneralSkillPackageUploadRequest(
                tenant_id="tenant_demo",
                filename="nuwa-skill.zip",
                content_base64=base64.b64encode(package.getvalue()).decode("ascii"),
                status="published",
            ),
            db,
            _admin_user(),
        )

        assert row.slug == "nuwa-skill"
        assert row.name == "Nuwa Skill"
        assert [file.path for file in row.skill_files] == [
            "SKILL.md",
            "scripts/run.py",
            "assets/config.json",
        ]
        assert row.skill_markdown.startswith("---\nname: Nuwa Skill")


def test_import_general_skill_package_upload_treats_single_markdown_as_skill_md() -> None:
    markdown = "---\nname: Single file skills\nslug: single-file-skill\n---\n\n# Single file skills\n"

    with _test_session() as db:
        _seed_minimal_tenant(db)
        row = import_general_skill_package(
            GeneralSkillPackageUploadRequest(
                tenant_id="tenant_demo",
                filename="readme.md",
                content_base64=base64.b64encode(markdown.encode("utf-8")).decode("ascii"),
                status="published",
            ),
            db,
            _admin_user(),
        )

        assert row.slug == "single-file-skill"
        assert [file.path for file in row.skill_files] == ["SKILL.md"]


def test_import_clawhub_skill_reads_github_directory_package(monkeypatch) -> None:
    def fake_json(url: str):  # noqa: ANN001
        if url == "https://api.github.com/repos/example/skill-pack/contents/weather?ref=main":
            return [
                {
                    "type": "file",
                    "path": "weather/SKILL.md",
                    "download_url": "https://raw.githubusercontent.com/example/skill-pack/main/weather/SKILL.md",
                    "size": 46,
                },
                {
                    "type": "dir",
                    "path": "weather/scripts",
                },
                {
                    "type": "file",
                    "path": "weather/data/cities.json",
                    "download_url": "https://raw.githubusercontent.com/example/skill-pack/main/weather/data/cities.json",
                    "size": 24,
                },
            ]
        if (
            url
            == "https://api.github.com/repos/example/skill-pack/contents/weather/scripts?ref=main"
        ):
            return [
                {
                    "type": "file",
                    "path": "weather/scripts/run.py",
                    "download_url": "https://raw.githubusercontent.com/example/skill-pack/main/weather/scripts/run.py",
                    "size": 12,
                }
            ]
        raise AssertionError(f"unexpected github api url: {url}")

    def fake_download(url: str):  # noqa: ANN001
        content = {
            "https://raw.githubusercontent.com/example/skill-pack/main/weather/SKILL.md": "---\nname: Catalogue weather\nslug: weather-dir\n---\n\n# Weather\n",
            "https://raw.githubusercontent.com/example/skill-pack/main/weather/scripts/run.py": "print('ok')\n",
            "https://raw.githubusercontent.com/example/skill-pack/main/weather/data/cities.json": '{"Beijing":"101010100"}',
        }.get(url)
        if content is None:
            raise AssertionError(f"unexpected raw url: {url}")
        return content.encode("utf-8"), "text/plain"

    monkeypatch.setattr("app.api.general_skills._download_json", fake_json)
    monkeypatch.setattr("app.api.general_skills._download_url", fake_download)

    with _test_session() as db:
        _seed_minimal_tenant(db)
        row = import_clawhub_skill(
            GeneralSkillClawHubImportRequest(
                tenant_id="tenant_demo",
                source="https://github.com/example/skill-pack/tree/main/weather",
            ),
            db,
            _admin_user(),
        )

        assert row.slug == "weather-dir"
        assert [file.path for file in row.skill_files] == [
            "SKILL.md",
            "scripts/run.py",
            "data/cities.json",
        ]
        assert row.skill_files[1].content == "print('ok')\n"


def test_import_clawhub_skill_follows_page_to_real_skill_package(monkeypatch) -> None:
    def fake_download(url: str):  # noqa: ANN001
        if url == "https://clawhub.example/skills/weather":
            return (
                b'<html><a href="https://github.com/example/skill-pack/tree/main/weather">download</a></html>',
                "text/html",
            )
        content = {
            "https://raw.githubusercontent.com/example/skill-pack/main/weather/SKILL.md": "---\nname: Page Weather\nslug: weather-page\n---\n\n# Weather\n",
        }.get(url)
        if content is None:
            raise AssertionError(f"unexpected url: {url}")
        return content.encode("utf-8"), "text/plain"

    def fake_json(url: str):  # noqa: ANN001
        assert url == "https://api.github.com/repos/example/skill-pack/contents/weather?ref=main"
        return [
            {
                "type": "file",
                "path": "weather/SKILL.md",
                "download_url": "https://raw.githubusercontent.com/example/skill-pack/main/weather/SKILL.md",
                "size": 46,
            }
        ]

    monkeypatch.setattr("app.api.general_skills._download_json", fake_json)
    monkeypatch.setattr("app.api.general_skills._download_url", fake_download)

    with _test_session() as db:
        _seed_minimal_tenant(db)
        row = import_clawhub_skill(
            GeneralSkillClawHubImportRequest(
                tenant_id="tenant_demo", source="https://clawhub.example/skills/weather"
            ),
            db,
            _admin_user(),
        )

        assert row.slug == "weather-page"
        assert row.skill_files[0].path == "SKILL.md"


def test_import_clawhub_skill_uses_clawhub_download_api_for_page_url(monkeypatch) -> None:
    package = BytesIO()
    with ZipFile(package, "w") as archive:
        archive.writestr(
            "SKILL.md",
            "---\nname: weather\n---\n\n# Weather\n",
        )
        archive.writestr("scripts/weather.py", "print('weather')\n")
        archive.writestr("references/weather_details.md", "# details\n")

    calls: list[str] = []

    def fake_download(url: str):  # noqa: ANN001
        calls.append(url)
        assert url == "https://wry-manatee-359.convex.site/api/v1/download?slug=maomao-weather"
        return package.getvalue(), "application/zip"

    monkeypatch.setattr("app.api.general_skills._download_url", fake_download)

    with _test_session() as db:
        _seed_minimal_tenant(db)
        row = import_clawhub_skill(
            GeneralSkillClawHubImportRequest(
                tenant_id="tenant_demo",
                source="https://clawhub.ai/maomaoshuo/maomao-weather",
            ),
            db,
            _admin_user(),
        )

        assert calls == ["https://wry-manatee-359.convex.site/api/v1/download?slug=maomao-weather"]
        assert row.name == "weather"
        assert row.slug == "maomao-weather"
        assert row.homepage == "https://clawhub.ai/maomaoshuo/maomao-weather"
        assert [file.path for file in row.skill_files] == [
            "SKILL.md",
            "scripts/weather.py",
            "references/weather_details.md",
        ]


def test_import_clawhub_skill_accepts_cli_slug(monkeypatch) -> None:
    package = BytesIO()
    with ZipFile(package, "w") as archive:
        archive.writestr("SKILL.md", "---\nname: weather\n---\n\n# Weather\n")

    def fake_download(url: str):  # noqa: ANN001
        assert url == "https://wry-manatee-359.convex.site/api/v1/download?slug=maomao-weather"
        return package.getvalue(), "application/zip"

    monkeypatch.setattr("app.api.general_skills._download_url", fake_download)

    with _test_session() as db:
        _seed_minimal_tenant(db)
        row = import_clawhub_skill(
            GeneralSkillClawHubImportRequest(tenant_id="tenant_demo", source="maomao-weather"),
            db,
            _admin_user(),
        )

        assert row.slug == "maomao-weather"
        assert row.skill_files[0].content.startswith("---\nname: weather")


def test_import_clawhub_skill_rejects_plain_html_page(monkeypatch) -> None:
    def fake_download(url: str):  # noqa: ANN001
        assert url == "https://clawhub.example/skills/weather"
        return b"<html><body>skill landing page without package</body></html>", "text/html"

    monkeypatch.setattr("app.api.general_skills._download_url", fake_download)

    with _test_session() as db:
        _seed_minimal_tenant(db)
        try:
            import_clawhub_skill(
                GeneralSkillClawHubImportRequest(
                    tenant_id="tenant_demo", source="https://clawhub.example/skills/weather"
                ),
                db,
                _admin_user(),
            )
        except HTTPException as error:
            assert error.status_code == 400
            assert "direct link to SKILL.md instead of an HTML page" in str(error.detail)
        else:
            raise AssertionError("plain HTML page must not be imported as SKILL.md")


def test_general_skill_archive_publish_and_delete_api(monkeypatch) -> None:
    captured_model_ids: list[str] = []
    read_queries: list[str] = []

    def fake_run(db, slug, request):
        model_config = sys.modules[run_general_skill.__module__]._get_request_model(db, request.tenant_id, request.model_config_id)
        captured_model_ids.append(model_config.id)
        query = request.message.split(" ", 2)[2]
        if request._read_only:
            query, _, instructions = query.partition("\n")
            assert "Do not run scripts, call business tools or modify files." in instructions
            read_queries.append(query)
            return GeneralSkillRunResponse(
                skill_slug=slug,
                operation="read",
                structured_result={"success": True, "operation": "read"},
                reply=f"{query} read",
            )
        return {
            "skill_slug": slug,
            "execution_trace": [],
            "generated_code": "",
            "stdout": "",
            "stderr": "",
            "structured_result": {"success": True},
            "reply": f"{query} ok",
        }

    monkeypatch.setattr(sys.modules[run_general_skill.__module__], "_execute_skill_test", fake_run)

    with _test_session() as db:
        _seed_minimal_tenant(db)
        db.add(
            AgentProfile(
                id="agent_overall", tenant_id="tenant_demo", name="Marketplace", is_overall=True
            )
        )
        db.add(
            ModelConfig(
                id="model_selected",
                tenant_id="tenant_demo",
                name="Selected model",
                api_key_encrypted=encrypt_secret("selected-key"),
                model="selected",
                enabled=True,
            )
        )
        db.commit()
        imported = import_general_skill(
            GeneralSkillImportRequest(
                tenant_id="tenant_demo",
                name="Weather",
                slug="weather-lookup",
                markdown=WEATHER_SKILL_MD,
            ),
            db,
            _admin_user(),
        )

        archived = archive_general_skill(
            imported.slug, "tenant_demo", db, current_user=_admin_user()
        )
        assert archived.status == "archived"
        try:
            run_general_skill(
                imported.slug,
                GeneralSkillRunRequest(
                    tenant_id="tenant_demo", user_id="user_demo", query="Weather in Beijing"
                ),
                db,
                _admin_user(),
            )
        except HTTPException as error:
            assert error.status_code == 404
            assert "unpublished" in str(error.detail)
            assert not captured_model_ids
        else:
            raise AssertionError("archived general skill should not run")

        published = publish_general_skill(
            imported.slug, "tenant_demo", db, current_user=_admin_user()
        )
        assert published.status == "published"
        result = run_general_skill(
            imported.slug,
            GeneralSkillRunRequest(tenant_id="tenant_demo", user_id="user_demo", query="Weather in Beijing"),
            db,
            _admin_user(),
        )
        assert result["reply"] == "Weather in Beijing ok"

        selected_result = run_general_skill(
            imported.slug,
            GeneralSkillRunRequest(
                tenant_id="tenant_demo",
                user_id="user_demo",
                query="Shanghai weather",
                model_config_id="model_selected",
            ),
            db,
            _admin_user(),
        )
        assert selected_result["reply"] == "Shanghai weather ok"
        assert captured_model_ids[-1] == "model_selected"

        read_result = run_general_skill(
            imported.slug,
            GeneralSkillRunRequest(
                tenant_id="tenant_demo",
                user_id="user_demo",
                query="Describe this skill",
                operation="read",
            ),
            db,
            _admin_user(),
        )
        assert read_result.operation == "read"
        assert read_result.reply == "Describe this skill read"
        assert read_queries == ["Describe this skill"]

        deleted = delete_general_skill(
            imported.slug,
            "tenant_demo",
            db,
            agent_id="agent_overall",
            current_user=_admin_user(),
        )
        assert deleted == {"status": "hidden", "slug": "weather-lookup"}
        assert list_general_skills("tenant_demo", db) == []
        try:
            get_general_skill(imported.slug, "tenant_demo", db)
        except HTTPException as error:
            assert error.status_code == 404
        else:
            raise AssertionError("deleted general skill should be gone")


@pytest.mark.anyio
@pytest.mark.parametrize("streaming", [False, True])
async def test_general_skill_test_modes_share_the_harness_execution(monkeypatch, streaming) -> None:
    test_engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(test_engine)
    captured_requests = []

    def fail_legacy_runner(*args, **kwargs):  # noqa: ANN002, ANN003
        raise AssertionError("legacy GeneralSkillRunner must not handle skill tests")

    def fake_handle_turn(self, request):  # noqa: ANN001
        captured_requests.append(request)
        self.db.add(
            AgentEvent(
                tenant_id=request.tenant_id,
                session_id=request.session_id,
                event_type="general_skill_trace",
                payload_json={
                    "phase": "instructions_loaded",
                    "text": "Skill instructions loaded",
                },
            )
        )
        self.db.add(
            Message(
                tenant_id=request.tenant_id,
                session_id=request.session_id,
                role="assistant",
                content="The weather is clear in Beijing",
                metadata_json={"harness_artifacts": [{"path": "weather.txt"}]},
            )
        )
        self.db.commit()
        return ChatTurnResponse(
            reply="The weather is clear in Beijing",
            session_id=request.session_id,
            session_state={
                "session_id": request.session_id,
                "tenant_id": request.tenant_id,
                "status": "active",
            },
        )

    general_skills_module = sys.modules[run_general_skill.__module__]
    monkeypatch.setattr(general_skills_module, "engine", test_engine)
    monkeypatch.setattr(general_skills_module.AgentLoop, "handle_turn", fake_handle_turn)
    monkeypatch.setattr(GeneralSkillRunner, "run", fail_legacy_runner)

    with Session(test_engine) as db:
        _seed_minimal_tenant(db)
        db.add(
            AgentProfile(
                id="agent_overall",
                tenant_id="tenant_demo",
                name="Marketplace",
                is_overall=True,
            )
        )
        db.commit()
        imported = import_general_skill(
            GeneralSkillImportRequest(
                tenant_id="tenant_demo",
                name="Weather",
                slug="weather-harness",
                markdown=WEATHER_SKILL_MD,
                status="published",
            ),
            db,
            _admin_user(),
        )
        response = (run_general_skill_stream if streaming else run_general_skill)(
            imported.slug,
            GeneralSkillRunRequest(
                tenant_id="tenant_demo",
                agent_id="agent_overall",
                user_id="user_demo",
                query="Weather in Beijing",
            ),
            db,
            _admin_user(),
        )
        if streaming:
            chunks = [chunk async for chunk in response.body_iterator]
            body = "".join(chunk.decode("utf-8") if isinstance(chunk, bytes) else chunk for chunk in chunks)
        else:
            body = response.model_dump_json()
        debug_session = db.exec(
            select(ChatSession).where(ChatSession.channel == "skill_test")
        ).one()

    assert captured_requests
    assert captured_requests[0].message == f"/skill {imported.id} Weather in Beijing"
    assert captured_requests[0].user_id == _admin_user().id
    assert captured_requests[0].message_visibility == "internal"
    assert debug_session.id == captured_requests[0].session_id
    if streaming:
        assert '"execution_engine": "harness_v3"' in body
        assert "Skill instructions loaded" in body
    assert "The weather is clear in Beijing" in body
    assert "weather.txt" in body


def test_non_overall_agent_delete_hides_general_skill_only_in_branch() -> None:
    with _test_session() as db:
        _seed_minimal_tenant(db)
        db.add(
            AgentProfile(
                id="agent_overall", tenant_id="tenant_demo", name="Shared resources", is_overall=True
            )
        )
        db.add(
            AgentProfile(
                id="agent_branch", tenant_id="tenant_demo", name="Client service branch", is_overall=False
            )
        )
        imported = import_general_skill(
            GeneralSkillImportRequest(
                tenant_id="tenant_demo",
                name="Weather",
                slug="weather-lookup",
                markdown=WEATHER_SKILL_MD,
            ),
            db,
            _admin_user(),
        )
        db.commit()

        deleted = delete_general_skill(
            imported.slug,
            "tenant_demo",
            db,
            agent_id="agent_branch",
            current_user=_admin_user(),
        )

        assert deleted == {"status": "hidden", "slug": "weather-lookup"}
        assert get_general_skill(imported.slug, "tenant_demo", db).slug == "weather-lookup"
        assert list_general_skills("tenant_demo", db, agent_id="agent_branch") == []
        assert (
            list_general_skills("tenant_demo", db, agent_id="agent_overall")[0].slug == "weather-lookup"
        )


def test_scene_layer_prompt_contract_mentions_general_skill_tools() -> None:
    prompt_dir = Path(__file__).resolve().parents[1] / "app" / "llm" / "prompts"

    router_prompt = (prompt_dir / "router_prompt.md").read_text(encoding="utf-8")
    step_prompt = (prompt_dir / "step_agent_general_skill_rules.md").read_text(encoding="utf-8")
    reflection_prompt = (prompt_dir / "reflection_prompt.md").read_text(encoding="utf-8")

    assert "Match published workflows" in router_prompt
    assert "Do not read the SOP graph, infer business rules, pick general skills" in router_prompt
    assert "A general skill is a secondary capability" in step_prompt
    assert "Choose target_tool_name only from step_result or tool_result" in reflection_prompt
    assert "Retry general_skill.<slug> only if explicitly present" in reflection_prompt


def test_general_skill_runner_repairs_failed_code(monkeypatch) -> None:
    calls: list[str] = []

    def fake_init(self, model_config):  # noqa: ANN001
        return None

    def fake_generate_json(self, system_prompt, payload):  # noqa: ANN001
        phase = payload["_agent_stage"]["phase"]
        if phase == "Step Agent / General Skill Repair":
            calls.append("repair")
            return {
                "code": (
                    "import json\n"
                    "payload=json.loads(input())\n"
                    "print(json.dumps({'success': True, 'city': 'Beijing', 'weather': 'Clear', 'query': payload['query']}, ensure_ascii=False))\n"
                ),
                "rationale": "Fix failed output",
            }
        if phase == "Step Agent / General Skill Plan":
            calls.append("runner")
            return {
                "code": "import json\nprint(json.dumps({'success': False, 'error': 'first_fail'}, ensure_ascii=False))\n",
                "rationale": "First attempt failed",
            }
        if phase == "Response Generator / General Skill Reply":
            calls.append("reply")
            assert payload["structured_result"]["success"] is True
            return {"reply": "Beijing is clear today."}
        raise AssertionError("unexpected prompt")

    monkeypatch.setattr(LLMClient, "__init__", fake_init)
    monkeypatch.setattr(LLMClient, "generate_json", fake_generate_json)

    skill = GeneralSkill(
        tenant_id="tenant_demo",
        slug="weather-lookup",
        name="City weather",
        description="City weather lookup",
        homepage="https://www.weather.com.cn/",
        skill_markdown=WEATHER_SKILL_MD,
        status="published",
    )
    model_config = ModelConfig(
        tenant_id="tenant_demo",
        name="Fake model",
        api_key_encrypted=encrypt_secret("test-key"),
        model="fake",
        is_default=True,
        enabled=True,
    )

    events: list[dict] = []

    response = GeneralSkillRunner().run(
        skill, "How’s the weather today in Beijing", model_config, max_attempts=2, event_sink=events.append
    )

    assert response.reply == "Beijing is clear today."
    assert response.structured_result["success"] is True
    assert calls == ["runner", "repair", "reply"]
    assert any(item["phase"] == "reflection_retrying" for item in response.execution_trace)
    assert any(item["phase"] == "stdout_chunk" and "first_fail" in item["text"] for item in events)


def test_general_skill_runner_materializes_folder_package(monkeypatch) -> None:
    calls: list[str] = []

    def fake_init(self, model_config):  # noqa: ANN001
        return None

    def fake_generate_json(self, system_prompt, payload):  # noqa: ANN001
        phase = payload["_agent_stage"]["phase"]
        if phase == "Step Agent / General Skill Plan":
            calls.append("runner")
            assert payload["skill"]["package"]["file_count"] == 2
            assert [item["path"] for item in payload["skill"]["package"]["files"]] == [
                "SKILL.md",
                "data/city.txt",
            ]
            return {
                "code": (
                    "import json\n"
                    "from pathlib import Path\n"
                    "payload=json.loads(input())\n"
                    "city=(Path(payload['skill_workspace'])/'data'/'city.txt').read_text(encoding='utf-8').strip()\n"
                    "print(json.dumps({'success': True, 'city': city, 'files': payload['skill_files']}, ensure_ascii=False))\n"
                ),
                "rationale": "Read the data file from the skill directory.",
            }
        if phase == "Reflection / General Skill Review":
            calls.append("review")
            assert payload["structured_result"]["city"] == "Beijing"
            return {
                "result_sufficient": True,
                "needs_retry": False,
                "terminal": False,
                "reason": "Directory file read successfully.",
            }
        if phase == "Response Generator / General Skill Reply":
            calls.append("reply")
            assert payload["structured_result"]["city"] == "Beijing"
            return {"reply": "The city listed in the skill package is Beijing."}
        raise AssertionError("unexpected prompt")

    monkeypatch.setattr(LLMClient, "__init__", fake_init)
    monkeypatch.setattr(LLMClient, "generate_json", fake_generate_json)

    skill = GeneralSkill(
        tenant_id="tenant_demo",
        slug="folder-weather",
        name="Directory weather skills",
        description="Read directory data",
        skill_markdown="# Directory weather skills\nRead data/city.txt.",
        skill_files_json=[
            {"path": "SKILL.md", "content": "# Directory weather skills\nRead data/city.txt."},
            {"path": "data/city.txt", "content": "Beijing"},
        ],
        status="published",
    )
    model_config = ModelConfig(
        tenant_id="tenant_demo",
        name="Fake model",
        api_key_encrypted=encrypt_secret("test-key"),
        model="fake",
        is_default=True,
        enabled=True,
    )

    response = GeneralSkillRunner().run(skill, "Check out the cities in the catalogue", model_config, max_attempts=1)

    assert response.reply == "The city listed in the skill package is Beijing."
    assert response.structured_result["city"] == "Beijing"
    assert response.structured_result["files"] == ["SKILL.md", "data/city.txt"]
    assert calls == ["runner", "review", "reply"]


def test_general_skill_runner_executes_bash_package_command(monkeypatch) -> None:
    calls: list[str] = []

    def fake_init(self, model_config):  # noqa: ANN001
        return None

    def fake_generate_json(self, system_prompt, payload):  # noqa: ANN001
        phase = payload["_agent_stage"]["phase"]
        if phase == "Step Agent / General Skill Plan":
            calls.append("runner")
            assert payload["skill"]["package"]["file_count"] == 2
            assert payload["runtime"]["languages"] == ["bash", "python"]
            return {
                "runtime": "bash",
                "code": 'set -euo pipefail\ncd "$SKILL_WORKSPACE"\nprintf \'%s\\n\' "$ARGUMENTS" | python3 scripts/weather.py\n',
                "rationale": "The skill allows Bash and documents how to invoke scripts/weather.py.",
            }
        if phase == "Reflection / General Skill Review":
            calls.append("review")
            assert payload["structured_result"]["city"] == "Beijing"
            return {
                "result_sufficient": True,
                "needs_retry": False,
                "terminal": False,
                "reason": "Bash ran the bundled script and returned a result.",
            }
        if phase == "Response Generator / General Skill Reply":
            calls.append("reply")
            return {"reply": "Beijing is clear today."}
        raise AssertionError("unexpected prompt")

    monkeypatch.setattr(LLMClient, "__init__", fake_init)
    monkeypatch.setattr(LLMClient, "generate_json", fake_generate_json)

    skill = GeneralSkill(
        tenant_id="tenant_demo",
        slug="weather-lookup",
        name="City weather",
        description="City weather lookup",
        skill_markdown=(
            "---\n"
            "allowed-tools: Bash\n"
            "---\n"
            '```bash\nprintf \'%s\\n\' "$ARGUMENTS" | python3 "scripts/weather.py"\n```\n'
        ),
        skill_files_json=[
            {
                "path": "SKILL.md",
                "content": '---\nallowed-tools: Bash\n---\n```bash\nprintf \'%s\\n\' "$ARGUMENTS" | python3 "scripts/weather.py"\n```\n',
            },
            {
                "path": "scripts/weather.py",
                "content": (
                    "import json, sys\n"
                    "query=sys.stdin.read().strip()\n"
                    "print(json.dumps({'success': True, 'city': 'Beijing', 'query': query}, ensure_ascii=False))\n"
                ),
            },
        ],
        status="published",
    )
    model_config = ModelConfig(
        tenant_id="tenant_demo",
        name="Fake model",
        api_key_encrypted=encrypt_secret("test-key"),
        model="fake",
        is_default=True,
        enabled=True,
    )

    response = GeneralSkillRunner().run(skill, "How’s the weather today in Beijing", model_config, max_attempts=1)

    assert response.reply == "Beijing is clear today."
    assert response.structured_result["city"] == "Beijing"
    assert calls == ["runner", "review", "reply"]
    plan_events = [item for item in response.execution_trace if item["phase"] == "plan_created"]
    assert plan_events[0]["runtime"] == "bash"


def test_general_skill_runner_has_requests_in_runtime(monkeypatch) -> None:
    calls: list[str] = []

    def fake_init(self, model_config):  # noqa: ANN001
        return None

    def fake_generate_json(self, system_prompt, payload):  # noqa: ANN001
        phase = payload["_agent_stage"]["phase"]
        if phase == "Step Agent / General Skill Plan":
            calls.append("runner")
            return {
                "runtime": "python",
                "code": (
                    "import json\n"
                    "import requests\n"
                    "payload=json.loads(input())\n"
                    "print(json.dumps({"
                    "'success': True, "
                    "'query': payload['query'], "
                    "'requests_available': bool(requests.__version__)"
                    "}, ensure_ascii=False))\n"
                ),
                "rationale": "Check whether the skill runtime includes requests.",
            }
        if phase == "Reflection / General Skill Review":
            calls.append("review")
            assert payload["structured_result"]["requests_available"] is True
            return {
                "result_sufficient": True,
                "needs_retry": False,
                "terminal": False,
                "reason": "The requests package is available.",
            }
        if phase == "Response Generator / General Skill Reply":
            calls.append("reply")
            return {"reply": "The requests package is available."}
        raise AssertionError("unexpected prompt")

    monkeypatch.setattr(LLMClient, "__init__", fake_init)
    monkeypatch.setattr(LLMClient, "generate_json", fake_generate_json)

    skill = GeneralSkill(
        tenant_id="tenant_demo",
        slug="runtime-check",
        name="Operation environment check",
        description="Check Base",
        skill_markdown="# Operation environment check\nRequires requests.",
        status="published",
    )
    model_config = ModelConfig(
        tenant_id="tenant_demo",
        name="Fake model",
        api_key_encrypted=encrypt_secret("test-key"),
        model="fake",
        is_default=True,
        enabled=True,
    )

    response = GeneralSkillRunner().run(skill, "Inspection requests", model_config, max_attempts=1)

    assert response.reply == "The requests package is available."
    assert response.structured_result["requests_available"] is True
    assert calls == ["runner", "review", "reply"]


def test_general_skill_prompt_rejects_unlisted_external_apis() -> None:
    prompt = (
        Path(__file__).resolve().parents[1]
        / "app"
        / "llm"
        / "prompts"
        / "general_skill_runner_prompt.md"
    ).read_text(encoding="utf-8")

    assert "Never invent services, endpoints or fallback URLs" in prompt
    assert "runtime must be `bash` or `python`" in prompt


def test_general_skill_repair_prompt_uses_artifact_directory_contract() -> None:
    prompt = (
        Path(__file__).resolve().parents[1]
        / "app"
        / "llm"
        / "prompts"
        / "general_skill_repair_prompt.md"
    ).read_text(encoding="utf-8")

    assert "Save final downloads in ARTIFACT_DIR" in prompt
    assert "artifact_dir" in prompt
    assert "`OUTPUT_DIR`" not in prompt
    assert "output_dir" not in prompt


def test_general_skill_runner_reflects_failed_initial_plan(monkeypatch) -> None:
    calls: list[str] = []

    def fake_init(self, model_config):  # noqa: ANN001
        return None

    def fake_generate_json(self, system_prompt, payload):  # noqa: ANN001
        phase = payload["_agent_stage"]["phase"]
        if phase == "Step Agent / General Skill Repair":
            calls.append("repair")
            assert (
                payload["previous_attempts"][0]["structured_result"]["error"]
                == "plan_generation_failed"
            )
            return {
                "code": (
                    "import json\n"
                    "payload=json.loads(input())\n"
                    "print(json.dumps({'success': True, 'city': 'The gallery', 'weather': 'Cloudy', 'query': payload['query']}, ensure_ascii=False))\n"
                ),
                "rationale": "Return a valid runner JSON object",
            }
        if phase == "Step Agent / General Skill Plan":
            calls.append("runner_failed")
            raise LLMError("Model did not return valid JSON after retry")
        if phase == "Response Generator / General Skill Reply":
            calls.append("reply")
            assert payload["structured_result"]["success"] is True
            return {"reply": "It’s cloudy today."}
        raise AssertionError("unexpected prompt")

    monkeypatch.setattr(LLMClient, "__init__", fake_init)
    monkeypatch.setattr(LLMClient, "generate_json", fake_generate_json)

    skill = GeneralSkill(
        tenant_id="tenant_demo",
        slug="weather-lookup",
        name="City weather",
        description="City weather lookup",
        homepage="https://www.weather.com.cn/",
        skill_markdown=WEATHER_SKILL_MD,
        status="published",
    )
    model_config = ModelConfig(
        tenant_id="tenant_demo",
        name="Fake model",
        api_key_encrypted=encrypt_secret("test-key"),
        model="fake",
        is_default=True,
        enabled=True,
    )

    response = GeneralSkillRunner().run(skill, "Channel weather", model_config, max_attempts=2)

    assert response.reply == "It’s cloudy today."
    assert response.structured_result["success"] is True
    assert calls == ["runner_failed", "repair", "reply"]
    assert any(item["phase"] == "plan_failed" for item in response.execution_trace)
    assert any(item["phase"] == "reflection_retrying" for item in response.execution_trace)


def test_general_skill_runner_stops_on_non_retryable_failure(monkeypatch) -> None:
    calls: list[str] = []

    def fake_init(self, model_config):  # noqa: ANN001
        return None

    def fake_generate_json(self, system_prompt, payload):  # noqa: ANN001
        phase = payload["_agent_stage"]["phase"]
        if phase == "Step Agent / General Skill Plan":
            calls.append("runner")
            return {
                "code": (
                    "import json\n"
                    "print(json.dumps({"
                    "'success': False, "
                    "'error': 'source_unavailable', "
                    "'message': 'Weather sources are not available', "
                    "'attempted_urls': ['https://example.invalid/weather'], "
                    "'exception_type': 'TimeoutError', "
                    "'exception_message': 'timed out', "
                    "'retryable': False"
                    "}, ensure_ascii=False))\n"
                ),
                "rationale": "Return a non-retryable failure",
            }
        if phase == "Step Agent / General Skill Repair":
            calls.append("repair")
            raise AssertionError("non-retryable failure should not call repair")
        if phase == "Reflection / General Skill Review":
            calls.append("review")
            return {
                "result_sufficient": False,
                "needs_retry": True,
                "terminal": False,
                "reason": "Model wrongly suggests retrying",
            }
        if phase == "Response Generator / General Skill Reply":
            calls.append("reply")
            assert payload["structured_result"]["retryable"] is False
            return {"reply": "Current weather source not available, I suggest we try again later."}
        raise AssertionError("unexpected prompt")

    monkeypatch.setattr(LLMClient, "__init__", fake_init)
    monkeypatch.setattr(LLMClient, "generate_json", fake_generate_json)

    skill = GeneralSkill(
        tenant_id="tenant_demo",
        slug="weather-lookup",
        name="City weather",
        description="City weather lookup",
        homepage="https://www.weather.com.cn/",
        skill_markdown=WEATHER_SKILL_MD,
        status="published",
    )
    model_config = ModelConfig(
        tenant_id="tenant_demo",
        name="Fake model",
        api_key_encrypted=encrypt_secret("test-key"),
        model="fake",
        is_default=True,
        enabled=True,
    )

    response = GeneralSkillRunner().run(skill, "How’s the weather today in Beijing", model_config, max_attempts=10)

    assert response.reply == "Current weather source not available, I suggest we try again later."
    assert calls == ["runner", "review", "reply"]
    assert any(item["phase"] == "reflection_stopped" for item in response.execution_trace)


def _seed_minimal_tenant(db: Session) -> None:
    db.add(Tenant(id="tenant_demo", name="Demo"))
    db.add(_admin_user())
    db.add(
        User(
            id="user_demo",
            tenant_id="tenant_demo",
            username="user_demo",
            password_hash=hash_password("demo"),
        )
    )
    db.add(
        ModelConfig(
            tenant_id="tenant_demo",
            name="Fake model",
            api_key_encrypted=encrypt_secret("test-key"),
            model="fake",
            is_default=True,
            enabled=True,
        )
    )
    db.commit()


def _purchase_scene_skill() -> Skill:
    return Skill(
        tenant_id="tenant_demo",
        skill_id="purchase",
        name="Purchase flow",
        description="Helping users to buy commodities.",
        status="published",
        content_json={
            "business_domain": "commerce",
            "trigger_intents": ["Purchase", "Place an order"],
            "required_info": ["product_id"],
            "steps": [
                {
                    "step_id": "collect_product",
                    "name": "Collecting information on commodities",
                    "instruction": "Collection of goods that users want to buy.",
                    "expected_user_info": ["product_id"],
                    "allowed_actions": ["ask_user", "continue_flow"],
                }
            ],
        },
    )


def _test_session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)
    return Session(engine)
