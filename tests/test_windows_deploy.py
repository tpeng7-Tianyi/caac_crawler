from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WINDOWS = ROOT / "deploy" / "windows"


def test_windows_scripts_support_literal_project_paths_without_scheduling() -> None:
    bootstrap = (WINDOWS / "bootstrap.ps1").read_text(encoding="utf-8")
    runner = (WINDOWS / "run-sync-all.ps1").read_text(encoding="utf-8")
    dashboard = (WINDOWS / "run-dashboard.ps1").read_text(encoding="utf-8")
    combined = "\n".join((bootstrap, runner, dashboard))

    assert combined.count("Set-Location -LiteralPath $projectRoot") == 3
    assert "requirements.lock.txt" in bootstrap
    assert "--requirement $requirementsLock" in bootstrap
    assert "--no-deps --editable $projectRoot" in bootstrap
    assert "Get-Command node" in bootstrap
    assert "Get-Command node" in runner
    assert '"@oai/artifact-tool"' in bootstrap
    assert "Tee-Object -FilePath $logPath" in runner
    assert "schtasks" not in combined.lower()
    assert "/Applications" not in combined


def test_windows_dependency_export_contains_only_exact_runtime_versions() -> None:
    lines = [
        line.strip()
        for line in (WINDOWS / "requirements.lock.txt").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    ]
    assert lines
    assert all("==" in line for line in lines)
    assert any(line.startswith("playwright==") for line in lines)
    assert any(line.startswith("filelock==") for line in lines)
    assert any(line.startswith("streamlit==") for line in lines)
