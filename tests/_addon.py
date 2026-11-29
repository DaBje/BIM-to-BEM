"""Load BIM-to-BEM.py outside Blender for testing.

A minimal stand-in for the ``bpy`` module is registered first, so the add-on
file can be imported by plain Python.  Only the pure parts (sections 1-4 and
scene-free helpers) are meant to be tested this way.

Usage in a test:  from _addon import addon
"""
import importlib.util
import pathlib
import sys
import tempfile
import types

ADDON_FILE = pathlib.Path(__file__).resolve().parent.parent / "BIM-to-BEM.py"
USER_DIR = tempfile.mkdtemp(prefix="bim_to_bem_test_")


def _fake_bpy():
    bpy = types.ModuleType("bpy")

    bpy.types = types.ModuleType("bpy.types")
    for name in ("PropertyGroup", "UIList", "Panel", "Operator", "AddonPreferences"):
        setattr(bpy.types, name, type(name, (), {}))

    bpy.props = types.ModuleType("bpy.props")
    for name in ("StringProperty", "FloatProperty", "IntProperty", "BoolProperty",
                 "CollectionProperty", "EnumProperty", "PointerProperty"):
        setattr(bpy.props, name, lambda *args, **kwargs: None)

    bpy.utils = types.SimpleNamespace(
        user_resource=lambda kind, path="", create=False: str(
            pathlib.Path(USER_DIR, path).mkdir(parents=True, exist_ok=True)
            or pathlib.Path(USER_DIR, path)))
    bpy.app = types.SimpleNamespace(handlers=types.SimpleNamespace(depsgraph_update_post=[]))

    sys.modules["bpy"] = bpy
    sys.modules["bpy.types"] = bpy.types
    sys.modules["bpy.props"] = bpy.props
    return bpy


def _load():
    _fake_bpy()
    spec = importlib.util.spec_from_file_location("bim_to_bem", ADDON_FILE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


addon = _load()
