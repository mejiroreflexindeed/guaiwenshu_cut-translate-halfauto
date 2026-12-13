"""The project file: every edit is one saved step that can be undone, also after closing and reopening."""

from studio.store import Project

from conftest import cue


def add(project, *cues, label="添加"):
    return project.apply(label, [{"op": "add", "cue": item} for item in cues])


def test_times_are_kept_on_the_10ms_grid_and_end_after_start(project):
    change = add(project, cue(1234, 1236, "あ"), cue(5004, 4000, "い"))
    first, second = sorted(change["upsert"], key=lambda item: item["start"])
    assert (first["start"], first["end"]) == (1230, 1240)
    assert second["start"] == 5000 and second["end"] > second["start"]


def test_cues_come_back_in_time_order(project):
    add(project, cue(3000, 4000, "三"), cue(1000, 2000, "一"), cue(2000, 3000, "二"))
    assert [item["source"] for item in project.cues()] == ["一", "二", "三"]


def test_edit_undo_redo(project):
    cue_id = add(project, cue(0, 1000, "原文"))["upsert"][0]["id"]
    project.apply("修改译文", [{"op": "set", "id": cue_id, "fields": {"target": "译文"}}])
    assert project.history_state() == {"undo": "修改译文", "redo": None}

    undone = project.undo()
    assert undone["label"] == "修改译文" and project.cues()[0]["target"] == ""
    assert project.history_state() == {"undo": "添加", "redo": "修改译文"}

    project.redo()
    assert project.cues()[0]["target"] == "译文"


def test_undo_of_a_delete_restores_the_cue_and_undo_of_an_add_removes_it(project):
    cue_id = add(project, cue(0, 1000, "保留"))["upsert"][0]["id"]
    project.apply("删除", [{"op": "del", "id": cue_id}])
    assert project.cues() == []
    assert project.undo()["upsert"][0]["source"] == "保留"
    assert project.undo()["remove"] == [cue_id]
    assert project.cues() == [] and project.undo() is None


def test_a_new_edit_drops_the_redo_branch(project):
    cue_id = add(project, cue(0, 1000, "原文"))["upsert"][0]["id"]
    project.apply("第一次", [{"op": "set", "id": cue_id, "fields": {"target": "一"}}])
    project.undo()
    project.apply("第二次", [{"op": "set", "id": cue_id, "fields": {"target": "二"}}])
    assert project.redo() is None and project.cues()[0]["target"] == "二"


def test_several_operations_are_one_step(project):
    ids = [item["id"] for item in add(project, cue(0, 1000, "前半"), cue(1000, 2000, "后半"))["upsert"]]
    first, second = sorted(project.get(ids).values(), key=lambda item: item["start"])
    project.apply("合并", [{"op": "set", "id": first["id"], "fields": {"end": 2000, "source": "前半后半"}}, {"op": "del", "id": second["id"]}])
    assert len(project.cues()) == 1
    project.undo()
    assert [item["source"] for item in project.cues()] == ["前半", "后半"]


def test_work_done_by_the_program_can_be_kept_out_of_the_undo_list(project):
    cue_id = add(project, cue(0, 1000, "原文"))["upsert"][0]["id"]
    project.apply("自动翻译", [{"op": "set", "id": cue_id, "fields": {"target": "机器译文"}}], undoable=False)
    assert project.history_state()["undo"] == "添加" and project.cues()[0]["target"] == "机器译文"


def test_nothing_changes_when_the_edit_changes_nothing(project):
    cue_id = add(project, cue(0, 1000, "原文"))["upsert"][0]["id"]
    revision = project.meta("rev")
    change = project.apply("没变", [{"op": "set", "id": cue_id, "fields": {"source": "原文"}}])
    assert change["upsert"] == [] and project.meta("rev") == revision and project.history_state()["undo"] == "添加"


def test_only_cue_fields_can_be_edited_and_unknown_ids_are_ignored(project):
    cue_id = add(project, cue(0, 1000, "原文"))["upsert"][0]["id"]
    project.apply("改", [{"op": "set", "id": cue_id, "fields": {"id": "别的", "target": "译"}}, {"op": "set", "id": "不存在", "fields": {"target": "x"}}])
    assert [item["id"] for item in project.cues()] == [cue_id] and project.cues()[0]["target"] == "译"


def test_everything_survives_closing_and_reopening(project):
    cue_id = add(project, cue(0, 1000, "原文"))["upsert"][0]["id"]
    project.apply("修改译文", [{"op": "set", "id": cue_id, "fields": {"target": "译文"}}])
    project.put_term({"source": "アルダン", "target": "阿尔丹", "kind": "name", "note": ""})
    project.set_asr_blocks([(0, 120000), (120000, 240000)])
    project.finish_asr_block(0)
    project.close()

    again = Project(project.dir)
    try:
        assert again.cues()[0]["target"] == "译文"
        assert again.history_state()["undo"] == "修改译文"
        assert [term["target"] for term in again.terms()] == ["阿尔丹"]
        assert [block["done"] for block in again.asr_blocks()] == [1, 0]
        again.undo()
        assert again.cues()[0]["target"] == ""
    finally:
        again.close()
    project.db = __import__("sqlite3").connect(":memory:")      # the fixture closes it once more
