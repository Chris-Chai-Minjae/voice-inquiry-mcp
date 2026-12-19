import importlib.util
import sys
from pathlib import Path

import pytest

pytest.importorskip("PIL")

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "build_demo_video.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("build_demo_video", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["build_demo_video"] = module
    spec.loader.exec_module(module)
    return module


def test_concat_entry_escapes_single_quotes():
    module = _load_module()
    entry = module._concat_entry(Path("/tmp/a'b.mp4"))
    assert entry == "file '/tmp/a'\\''b.mp4'"


@pytest.mark.parametrize("missing", ["ffmpeg", "ffprobe"])
def test_require_binaries_reports_missing_tool(monkeypatch, missing):
    module = _load_module()

    def fake_which(name):
        if name == missing:
            return None
        return f"/usr/bin/{name}"

    monkeypatch.setattr(module.shutil, "which", fake_which)
    with pytest.raises(SystemExit) as exc:
        module._require_binaries()
    assert missing in str(exc.value)


def test_main_removes_auto_temp_work_dir(monkeypatch, tmp_path):
    module = _load_module()
    work = tmp_path / "auto-work"
    work.mkdir()
    monkeypatch.setattr(module, "_require_binaries", lambda: None)
    monkeypatch.setattr(module.tempfile, "mkdtemp", lambda prefix: str(work))
    monkeypatch.setattr(module, "build_video", lambda *args, **kwargs: None)
    monkeypatch.setattr(sys, "argv", ["build_demo_video.py", "--demo-dir", str(tmp_path)])
    module.main()
    assert not work.exists()


def test_main_removes_auto_temp_work_dir_on_error(monkeypatch, tmp_path):
    module = _load_module()
    work = tmp_path / "auto-work-error"
    work.mkdir()
    monkeypatch.setattr(module, "_require_binaries", lambda: None)
    monkeypatch.setattr(module.tempfile, "mkdtemp", lambda prefix: str(work))

    def fail(*args, **kwargs):
        raise RuntimeError("build failed")

    monkeypatch.setattr(module, "build_video", fail)
    monkeypatch.setattr(sys, "argv", ["build_demo_video.py", "--demo-dir", str(tmp_path)])
    with pytest.raises(RuntimeError, match="build failed"):
        module.main()
    assert not work.exists()
