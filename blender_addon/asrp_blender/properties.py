import bpy

from . import asset, compare


class ASRP_Result(bpy.types.PropertyGroup):
    label: bpy.props.StringProperty()
    run_name: bpy.props.StringProperty()
    run_dir: bpy.props.StringProperty()
    version: bpy.props.StringProperty()
    obj: bpy.props.PointerProperty(type=bpy.types.Object)
    frames: bpy.props.IntProperty()
    fps: bpy.props.IntProperty()


class ASRP_Motion(bpy.types.PropertyGroup):
    """One line of the motion list (what `asrp list-motions` printed)."""
    file: bpy.props.StringProperty()
    title: bpy.props.StringProperty()
    error: bpy.props.StringProperty()
    frames: bpy.props.IntProperty()
    fps: bpy.props.FloatProperty()
    source_tag: bpy.props.StringProperty()
    has_landmarks: bpy.props.BoolProperty()


class ASRP_AssetObject(bpy.types.PropertyGroup):
    """One of the objects Open asset made (role: skull, jaw, ...); the results are put on exactly these."""
    role: bpy.props.StringProperty()
    obj: bpy.props.PointerProperty(type=bpy.types.Object)


def register_properties():
    # WindowManager properties live only for the session; the scene's own (paths, loaded results) are saved with it.
    bpy.types.WindowManager.asrp_status = bpy.props.StringProperty()
    S = bpy.types.Scene
    S.asrp_scene_path = bpy.props.StringProperty(subtype="FILE_PATH", description="scene.json")
    S.asrp_trajectory_path = bpy.props.StringProperty(subtype="FILE_PATH", description="trajectory.json")
    S.asrp_runs_dir = bpy.props.StringProperty(subtype="DIR_PATH", description="Where run folders go; empty means <project>/runs")
    S.asrp_run_name = bpy.props.StringProperty(description="Optional name for the run folder")
    S.asrp_results = bpy.props.CollectionProperty(type=ASRP_Result)
    S.asrp_shown = bpy.props.IntProperty(default=-1, description="Index of the result on screen, -1 for none")
    S.asrp_show_messages = bpy.props.BoolProperty(description="Show the message of every check, not only of failed ones")
    S.asrp_asset_objects = bpy.props.CollectionProperty(type=ASRP_AssetObject)
    S.asrp_asset_scene = bpy.props.StringProperty(description="scene.json that Open asset imported")
    S.asrp_asset_export = bpy.props.StringProperty(description="The export folder the asset and the motions come from")
    S.asrp_asset_hidden = bpy.props.StringProperty(description="Objects Open asset hid because the asset was inside them")
    S.asrp_asset_run = bpy.props.StringProperty(description="The run folder whose result is on the asset's objects")
    S.asrp_asset_layer = bpy.props.StringProperty(description="physics or final: the layer on the asset's lips")
    S.asrp_attached = bpy.props.StringProperty(description="The result attached through Attach result (JSON): what the Results panel draws")
    S.asrp_source_result = bpy.props.StringProperty(description="The revision an attached result was made on (full digest, to copy)")
    S.asrp_source_open = bpy.props.StringProperty(description="The revision that was open when the result was attached (full digest, to copy)")
    S.asrp_asset_landmarks = bpy.props.PointerProperty(type=bpy.types.Object, description="The landmark dots (the sixth object of Open asset)")
    S.asrp_tet_choice = bpy.props.EnumProperty(items=asset.TET_CHOICES, default="coarse", name="Tet mesh",
                                               description="Which tet mesh Open asset imports with")
    S.asrp_asset_tet = bpy.props.StringProperty(description="The tet mesh choice the open asset was imported with")
    S.asrp_show_ziva = bpy.props.BoolProperty(name="Show Ziva's lips", update=lambda _self, _ctx: compare.sync_ziva(bpy.context),
                                              description="Show Ziva's lips (from the comparison) next to ours")
    S.asrp_show_heat = bpy.props.BoolProperty(name="Show difference as colours", update=lambda _self, _ctx: compare.sync_heat(bpy.context),
                                              description="Colour our lips by the difference from Ziva at the current frame")
    S.asrp_ziva_object = bpy.props.PointerProperty(type=bpy.types.Object, description="Ziva's lips (the comparison's playback package)")
    S.asrp_asset_units = bpy.props.StringProperty(description="The units line of the imported scene")
    S.asrp_asset_report = bpy.props.StringProperty(description="Lines of the import report, one per line")
    S.asrp_asset_setup = bpy.props.StringProperty(description="The Physics setup rows of the imported scene (JSON)")
    S.asrp_setup_check = bpy.props.StringProperty(description="The outcome of the last Check setup")
    S.asrp_highlight_object = bpy.props.PointerProperty(type=bpy.types.Object, description="The points that show the highlighted attachment")
    S.asrp_highlight = bpy.props.StringProperty(description="The attachment whose vertices are coloured on the lips, if any")
    S.asrp_show_landmarks = bpy.props.BoolProperty(default=True, name="Show landmarks", update=lambda self, _ctx: asset.sync_landmarks(self),
                                                   description="Show the landmarks' rest positions as dots (hidden while a result is on the asset)")
    S.asrp_asset_material = bpy.props.StringProperty(description="The material line of the imported scene, for the Asset section")
    S.asrp_motions = bpy.props.CollectionProperty(type=ASRP_Motion)
    S.asrp_motion_index = bpy.props.IntProperty(default=-1, description="The motion picked for the next run, -1 for none")


def unregister_properties(S):
    for name in ("asrp_attached", "asrp_source_result", "asrp_source_open", "asrp_highlight_object", "asrp_ziva_object", "asrp_show_heat", "asrp_show_ziva", "asrp_asset_tet", "asrp_tet_choice", "asrp_show_landmarks", "asrp_highlight", "asrp_setup_check", "asrp_asset_setup", "asrp_asset_report", "asrp_asset_units",
                 "asrp_asset_landmarks", "asrp_asset_material", "asrp_motion_index", "asrp_motions", "asrp_asset_layer", "asrp_asset_run", "asrp_asset_export", "asrp_asset_hidden",
                 "asrp_asset_scene", "asrp_asset_objects", "asrp_show_messages", "asrp_shown", "asrp_results", "asrp_run_name", "asrp_runs_dir",
                 "asrp_trajectory_path", "asrp_scene_path"):
        delattr(S, name)
    del bpy.types.WindowManager.asrp_status
