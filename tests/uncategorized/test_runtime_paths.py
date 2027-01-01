import os
import sys
from unittest import mock
import pytest
from src.runtime_paths import get_app_root, get_default_data_dir


def test_get_app_root_normal_run():
    """Verify that get_app_root returns the repository root parent of src/ when not frozen."""
    with mock.patch.object(sys, "frozen", False, create=True):
        app_root = get_app_root()
        # Verify it is a valid directory path and matches expected parent structure
        assert os.path.isdir(app_root)
        assert os.path.exists(os.path.join(app_root, "src"))


def test_get_app_root_frozen_with_meipass():
    """Verify that get_app_root returns the sys._MEIPASS directory when frozen by PyInstaller."""
    mock_meipass = os.path.abspath("mock_meipass_dir")
    with mock.patch.object(sys, "frozen", True, create=True), \
         mock.patch.object(sys, "_MEIPASS", mock_meipass, create=True):
        app_root = get_app_root()
        assert app_root == mock_meipass


def test_get_app_root_frozen_without_meipass():
    """Verify that get_app_root falls back to the sys.executable parent directory when frozen but _MEIPASS is absent."""
    mock_exe_path = os.path.join(os.path.abspath("mock_exe_dir"), "Zephyrus.exe")
    with mock.patch.object(sys, "frozen", True, create=True), \
         mock.patch.object(sys, "executable", mock_exe_path, create=True):
        # Remove sys._MEIPASS if it exists in the test process environment
        if hasattr(sys, "_MEIPASS"):
            delattr(sys, "_MEIPASS")
        app_root = get_app_root()
        assert app_root == os.path.abspath("mock_exe_dir")


def test_get_default_data_dir_normal():
    """Verify that get_default_data_dir resolves to get_app_root() / 'data' when not frozen."""
    with mock.patch.object(sys, "frozen", False, create=True):
        res = get_default_data_dir()
        assert res == os.path.join(get_app_root(), "data")


def test_get_default_data_dir_frozen():
    """Verify that get_default_data_dir resolves to a persistent user path under ~ when frozen."""
    with mock.patch.object(sys, "frozen", True, create=True):
        res = get_default_data_dir()
        expected = os.path.join(os.path.expanduser("~"), ".zephyrus", "data")
        assert res == expected


# ---------------------------------------------------------------------------
# Global user skill roots (slice 1)
# ---------------------------------------------------------------------------

def test_global_skill_paths_follow_home(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    from src import runtime_paths

    assert runtime_paths.get_zephyrus_home() == str(home / ".zephyrus")
    assert runtime_paths.get_user_skills_dir() == str(home / ".zephyrus" / "skills")
    assert runtime_paths.get_agents_skills_dir() == str(home / ".agents" / "skills")


def test_global_skill_paths_windows_home(monkeypatch, tmp_path):
    home = tmp_path / "profile"
    home.mkdir()
    from src import runtime_paths

    monkeypatch.setattr(runtime_paths.Path, "home", classmethod(lambda cls: home))
    assert runtime_paths.get_zephyrus_home() == str(home / ".zephyrus")
    assert runtime_paths.get_user_skills_dir() == str(home / ".zephyrus" / "skills")
    assert runtime_paths.get_agents_skills_dir() == str(home / ".agents" / "skills")


def test_frozen_data_dir_unchanged_by_global_helpers(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    with mock.patch.object(sys, "frozen", True, create=True):
        from src.runtime_paths import get_default_data_dir, get_user_skills_dir
        assert get_default_data_dir() == os.path.join(str(home), ".zephyrus", "data")
        assert get_user_skills_dir() == os.path.join(str(home), ".zephyrus", "skills")
        assert get_user_skills_dir() != get_default_data_dir()
