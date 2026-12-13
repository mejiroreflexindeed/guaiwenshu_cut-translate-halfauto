"""The service as the window uses it, on a real (tiny) video: project, editing, glossary, subtitle files, exports.

Recognition and translation models are not started here; those are covered by the acceptance runs on real media.
"""

import subprocess
import time
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def client(tools, tmp_path_factory):
    from studio.server import app

    with TestClient(app) as http:
        root = tmp_path_factory.mktemp("projects")
        assert http.put("/api/settings", json={"projects_root": str(root)}).status_code == 200
        yield http


def wait(client, project_id, timeout=120):
    """Until this project's jobs have ended; returns them."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        jobs = [job for job in client.get("/api/app").json()["jobs"] if job["project"] == project_id]
        if all(job["status"] not in ("queued", "running") for job in jobs):
            return jobs
        time.sleep(0.1)
    raise AssertionError("jobs did not finish")


@pytest.fixture(scope="module")
def opened(client, clip):
    full = client.post("/api/projects", json={"path": str(clip), "start": False}).json()
    project_id = full["project"]["id"]
    wait(client, project_id)
    return project_id


def ops(client, project_id, label, items):
    reply = client.post(f"/api/projects/{project_id}/ops", json={"label": label, "ops": items})
    assert reply.status_code == 200
    return reply.json()


def cues_of(client, project_id):
    return client.get(f"/api/projects/{project_id}").json()["cues"]


def gray_frame(ffmpeg, path, at):
    done = subprocess.run([ffmpeg, "-v", "error", "-ss", str(at), "-i", str(path), "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-"], capture_output=True, check=True)
    return np.frombuffer(done.stdout, dtype=np.uint8).astype(int)


def test_import_makes_a_project_that_plays_the_original(client, clip, opened):
    full = client.get(f"/api/projects/{opened}").json()
    project = full["project"]
    assert project["name"] == "短片" and project["media"]["video"]["codec"] == "h264" and project["cue_count"] == 0
    assert (project["preview"]["state"], project["preview"]["mode"]) == ("ready", "direct")
    assert Path(project["dir"], "project.db").is_file() and Path(project["source"]["path"]) == clip
    assert clip.stat().st_size == int(client.get(f"/api/projects/{opened}/video").headers["content-length"])
    part = client.get(f"/api/projects/{opened}/video", headers={"Range": "bytes=0-99"})
    assert part.status_code == 206 and len(part.content) == 100                       # the player seeks with ranges


def test_a_missing_file_is_refused_with_a_plain_message(client):
    reply = client.post("/api/projects", json={"path": r"C:\没有\这个文件.mp4"})
    assert reply.status_code == 422 and "找不到" in reply.json()["detail"]


def test_edit_undo_redo_through_the_api(client, opened):
    change = ops(client, opened, "添加字幕", [{"op": "add", "cue": {"start": 1000, "end": 2000, "source": "テスト字幕です。"}},
                                          {"op": "add", "cue": {"start": 2400, "end": 3600, "source": "カツ丼でいいですか。"}}])
    first, second = sorted(change["upsert"], key=lambda item: item["start"])
    assert change["issue_summary"]["error"] == 0          # "no translation yet" is only a finding once translation has run

    change = ops(client, opened, "修改译文", [{"op": "set", "id": first["id"], "fields": {"target": "这是测试字幕。"}}])
    assert change["upsert"][0]["target_by"] == "manual" and change["upsert"][0]["target_of"]
    assert change["history"]["undo"] == "修改译文"
    assert client.get(f"/api/projects/{opened}").json()["project"]["translated_count"] == 1

    assert client.post(f"/api/projects/{opened}/undo").json()["upsert"][0]["target"] == ""
    assert client.post(f"/api/projects/{opened}/redo").json()["upsert"][0]["target"] == "这是测试字幕。"
    assert client.post(f"/api/projects/{opened}/redo").json() == {"nothing": True}
    ops(client, opened, "修改译文", [{"op": "set", "id": second["id"], "fields": {"target": "猪排盖浇饭可以吗？"}}])


def test_glossary_entry_raises_and_clears_a_finding(client, opened):
    cue = next(item for item in cues_of(client, opened) if "カツ丼" in item["source"])
    reply = client.post(f"/api/projects/{opened}/terms", json={"source": "カツ丼", "target": "猪排盖饭", "kind": "term", "scope": "project"}).json()
    assert [item["rule"] for item in reply["issues"][cue["id"]]] == ["term"] and reply["affected"] == [cue["id"]]
    change = ops(client, opened, "修改译文", [{"op": "set", "id": cue["id"], "fields": {"target": "猪排盖饭可以吗？"}}])
    assert cue["id"] not in change["issues"]


def test_a_recognition_fix_corrects_existing_text_as_one_undo_step(client, opened):
    reply = client.post(f"/api/projects/{opened}/terms", json={"source": "テスト", "target": "試験", "kind": "asr_fix", "scope": "project"})
    assert reply.status_code == 200
    assert any(item["source"] == "試験字幕です。" for item in cues_of(client, opened))
    assert any(item["rule"] == "stale" for items in client.get(f"/api/projects/{opened}").json()["issues"].values() for item in items)
    client.post(f"/api/projects/{opened}/undo")
    assert any(item["source"] == "テスト字幕です。" for item in cues_of(client, opened))
    term = next(item for item in client.get(f"/api/projects/{opened}").json()["terms"] if item["source"] == "テスト")
    client.delete(f"/api/projects/{opened}/terms/{term['id']}")


def test_names_without_a_fixed_translation_are_listed(client, opened):
    first = sorted(cues_of(client, opened), key=lambda item: item["start"])[0]
    ops(client, opened, "修改原文", [{"op": "set", "id": first["id"], "fields": {"source": first["source"] + "フルールドシュマン"}}])
    found = client.get(f"/api/projects/{opened}/terms/candidates").json()["candidates"]
    assert [(item["word"], item["cues"]) for item in found] == [("フルールドシュマン", [first["id"]])]
    client.post(f"/api/projects/{opened}/terms", json={"source": "フルールドシュマン", "target": "芙蕾尔德舍曼", "kind": "term", "scope": "project"})
    assert client.get(f"/api/projects/{opened}/terms/candidates").json()["candidates"] == []
    client.post(f"/api/projects/{opened}/undo")
    term = next(item for item in client.get(f"/api/projects/{opened}").json()["terms"] if item["source"] == "フルールドシュマン")
    client.delete(f"/api/projects/{opened}/terms/{term['id']}")


def test_overlap_is_reported_and_fixed_with_one_click(client, opened):
    first, second = sorted(cues_of(client, opened), key=lambda item: item["start"])[:2]
    change = ops(client, opened, "调整时间", [{"op": "set", "id": first["id"], "fields": {"end": second["start"] + 300}}])
    assert "overlap" in [item["rule"] for item in change["issues"][first["id"]]]
    fixed = client.post(f"/api/projects/{opened}/fix", json={"cue_id": first["id"], "fix": "trim"}).json()
    assert fixed["upsert"][0]["end"] == second["start"] - 40 and first["id"] not in fixed["issues"]
    client.post(f"/api/projects/{opened}/undo")
    client.post(f"/api/projects/{opened}/undo")
    assert sorted(cues_of(client, opened), key=lambda item: item["start"])[0]["end"] == 2000


def test_a_finding_can_be_waved_through_and_brought_back(client, opened):
    cue = sorted(cues_of(client, opened), key=lambda item: item["start"])[0]
    ops(client, opened, "修改译文", [{"op": "set", "id": cue["id"], "fields": {"target": "テストの字幕"}}])
    assert "kana_left" in [item["rule"] for item in client.get(f"/api/projects/{opened}").json()["issues"][cue["id"]]]
    gone = client.post(f"/api/projects/{opened}/dismiss", json={"cue_id": cue["id"], "rule": "kana_left"}).json()
    assert cue["id"] not in gone["issues"]
    back = client.post(f"/api/projects/{opened}/dismiss", json={"cue_id": cue["id"], "rule": "kana_left", "restore": True}).json()
    assert cue["id"] in back["issues"]
    client.post(f"/api/projects/{opened}/undo")


def test_preview_subtitles_are_the_same_text_the_export_burns(client, opened):
    preview = client.get(f"/api/projects/{opened}/subtitles.ass").text
    assert "Dialogue: 0,0:00:01.00,0:00:02.00,Main,,0,0,0,,这是测试字幕。" in preview
    files = client.post(f"/api/projects/{opened}/run", json={"kind": "subtitles", "formats": ["ass", "zh.srt", "ja.srt", "bilingual.srt", "zh.vtt"]}).json()["files"]
    by_suffix = {Path(name).name.split(".", 1)[1]: Path(name) for name in files}
    assert by_suffix["ass"].read_text(encoding="utf-8") == preview
    assert by_suffix["zh.srt"].read_bytes().startswith(b"\xef\xbb\xbf1\r\n00:00:01,000 --> 00:00:02,000\r\n")
    assert "テスト字幕です。" in by_suffix["ja.srt"].read_text(encoding="utf-8-sig")
    again = client.post(f"/api/projects/{opened}/run", json={"kind": "subtitles", "formats": ["zh.srt"]}).json()["files"]
    assert again[0] != str(by_suffix["zh.srt"]) and by_suffix["zh.srt"].exists()      # an earlier export is never overwritten


def test_soft_subtitle_export_keeps_the_original_streams_and_adds_tracks(client, tools, opened):
    job = client.post(f"/api/projects/{opened}/run", json={"kind": "export", "mode": "soft"}).json()["job"]
    done = next(item for item in wait(client, opened) if item["id"] == job["id"])
    assert done["status"] == "done", done["error"]
    target = Path(done["result"]["file"])
    listing = subprocess.run([tools["ffprobe"], "-v", "error", "-show_entries", "stream=codec_type,codec_name", "-of", "csv=p=0", str(target)],
                             capture_output=True, text=True, check=True).stdout.split()
    assert listing[:4] == ["h264,video", "aac,audio", "ass,subtitle", "subrip,subtitle"]


def test_burned_export_shows_the_subtitle_only_while_its_cue_lasts(client, tools, clip, opened):
    job = client.post(f"/api/projects/{opened}/run", json={"kind": "export", "mode": "burn"}).json()["job"]
    done = next(item for item in wait(client, opened) if item["id"] == job["id"])
    assert done["status"] == "done", done["error"]
    target = Path(done["result"]["file"])
    assert target.suffix == ".mp4" and not list(target.parent.glob("*.part*"))

    def changed(at):
        ours, theirs = gray_frame(tools["ffmpeg"], target, at), gray_frame(tools["ffmpeg"], clip, at)
        lower = slice(len(ours) * 2 // 3, None)
        return int((np.abs(ours[lower] - theirs[lower]) > 60).sum())
    assert changed(1.5) > 100            # 1.0–2.0 s: the first cue is on screen
    assert changed(0.5) < 20             # before it: only the picture
    assert changed(2.2) < 20             # between the two cues


def test_only_the_programs_own_page_may_call_the_api(client):
    assert client.get("/api/app", headers={"Origin": "http://evil.example"}).status_code == 403
    assert client.get("/api/app", headers={"Origin": "http://testserver"}).status_code == 200


def test_the_api_key_is_never_sent_back(client):
    assert client.post("/api/settings/key", json={"key": "sk-test-0000000000000000"}).json()["has_api_key"] is True
    public = client.get("/api/app").text
    assert "sk-test-0000000000000000" not in public
    assert client.post("/api/settings/key", json={"key": ""}).json()["has_api_key"] is False


def test_a_forgotten_project_keeps_its_files_and_can_be_opened_again(client, opened):
    directory = Path(client.get(f"/api/projects/{opened}").json()["project"]["dir"])
    count = len(cues_of(client, opened))
    assert client.delete(f"/api/projects/{opened}").json() == {"ok": True}
    assert opened not in [item["id"] for item in client.get("/api/app").json()["projects"]]
    assert (directory / "project.db").is_file()
    again = client.post("/api/projects/open", json={"dir": str(directory)}).json()
    assert again["project"]["id"] == opened and len(again["cues"]) == count and again["project"]["history"]["undo"]
