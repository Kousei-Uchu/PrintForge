"""The pose a print is measured in is remembered for each file and plate."""
from types import SimpleNamespace

from app.api.routes import sizes


def test_a_saved_pose_can_be_replaced_and_forgotten(tmp_path):
    cfg = SimpleNamespace(data_dir=tmp_path)
    pose = sizes.ScalePose(uncurl=False, bodies=[((1, 2, 3), (0, 0, 0, 1))])
    sizes.save_pose(4, 9, 0, sizes.ScalePoseIn(pose=pose), cfg)
    sizes.save_pose(4, 9, 2, sizes.ScalePoseIn(pose=pose), cfg)
    sizes.save_pose(4, 9, 0, sizes.ScalePoseIn(), cfg)
    assert list(sizes.saved_poses(4, cfg)) == ["9:2"]
    assert sizes.saved_poses(5, cfg) == {}
