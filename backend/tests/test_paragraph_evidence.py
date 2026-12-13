import asyncio
import json
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from threading import Event
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.security import create_access_token
from app.db.session import get_db
from app.main import app
from app.models.detection import Detection
from app.models.guest_session import GuestSession
from app.models.quota_usage import QuotaUsage
from app.services import evidence_features
from app.services.repre_guard_client import repre_guard_client
from test_detection_routes import LONG_TEXT
import test_evidence_engine as engine_tests

artifacts = engine_tests.artifacts
ready_engine = engine_tests.ready_engine

# Synthetic paragraph with four ASCII periods followed by a Chinese full stop.
LIBRARY_SENTENCES = (
    "周六一早,我推开社区图书馆临街的那扇玻璃门，看见几辆还书车并排停在窗边，车上的书已经摞得比旁边的矮书架还高.",
    "我先把童书和画册全拣出来放到一边，再把剩下的书按书脊上贴的索书号排成两排.",
    "那摞书最下面压着一本旧地图册，翻开封面才发现里面夹着一张手绘的街区图.",
    "图上用蓝铅笔画了一条从旧火车站穿过老街通往河边的路，路旁用红色小圆点标出了几家早就搬走的店铺，"
    "其中一家修鞋铺的位置恰好就在如今图书馆的阅览室门口.",
    "我把地图册放回架上，将那张街区图交给值班的馆员，请她帮忙找找上次借书的读者，没想到刚吃完午饭，"
    "一位老人就匆匆赶了过来，他说这是刚上小学的孙女照着他小时候上学的路线特意画的，"
    "这个周末他们正打算拿着这张图去找一找当年那座小石桥。",
)


def test_ascii_periods_map_to_original_chinese_sentence_slices():
    text = "".join(LIBRARY_SENTENCES)
    ends = evidence_features._paragraph_zh_period_ends(text)
    assert ends == [54, 91, 126, 199]
    assert [text[end - 1:end] for end in ends] == ["."] * 4
    assert tuple(text[start:end] for start, end in zip([0, *ends], [*ends, len(text)])) == LIBRARY_SENTENCES
    assert evidence_features.paragraph_sentence_lengths(text, "zh") == [50, 35, 33, 70, 105]
    assert len(evidence_features.split_sentences(text, "zh")) == 1


@pytest.mark.parametrize(
    ("left", "right", "lengths"),
    [
        ("浓度降至12.5mg/L.", "  后续监测继续。", [4, 6]),
        ("浓度降至0.5μmol/L.", "随后复测。", [4, 4]),
        ("结果见文献[2].", "后续开始复测。", [5, 6]),
        ("结果引用前人(Chen et al., 2020).", "1964年开始复测。", [6, 5]),
        ("🙂\t作者报告“结果一致.”", " 后续结果吻合。", [8, 6]),
        ("作者说『结果一致』.", "「后续复测」已完成。", [7, 7]),
    ],
)
def test_clear_period_sentence_ends(left, right, lengths):
    text = left + right
    assert evidence_features._paragraph_zh_period_ends(text) == [len(left)]
    assert text[:len(left)] == left and text[len(left):] == right
    assert evidence_features.paragraph_sentence_lengths(text, "zh") == lengths


@pytest.mark.parametrize(
    "text",
    [
        "平均45.5岁，平均5.2±1.3天。结果一致。",
        "采用Dr. 张的方案和U.S. 指南，另见Chen et al. 的研究。",
        "工具版本为v2.1.3. 版说明补录。",
        "一. 背景说明。二. 方法说明。2.1. 实验步骤。",
        "详见 https://example.org/a.b 路径和 www.example.org/a.b 原文。",
        "文献编号为10.1234/title.v2.附录另见原刊。",
        "周某. 研究题名[J]. 某学报, 2020, 2(1):3-7.",
        "编写组. 参考书名. 北京:某出版社, 2019.",
        "张三. 研究题名. 2020.",
        "第一句。第二句！第三句？第四句!第五句?",
    ],
)
def test_protected_periods_keep_existing_sentence_lengths(text):
    assert evidence_features._paragraph_zh_period_ends(text) == []
    cleaned = evidence_features.clean_for_analysis(text).text
    baseline = evidence_features.effective_sentence_lengths(evidence_features.split_sentences(cleaned, "zh"), "zh")
    assert evidence_features.paragraph_sentence_lengths(text, "zh") == baseline


@pytest.fixture
def scan_client(db_session, monkeypatch, ready_engine):
    sessions = [
        GuestSession(id=str(uuid4()), refresh_token_hash=uuid4().hex,
                     expires_at=datetime.now(timezone.utc) + timedelta(hours=1))
        for _ in range(2)
    ]
    db_session.add_all(sessions)
    db_session.commit()
    headers = [
        {"Authorization": f"Bearer {create_access_token(subject=session.id, extra_claims={'sub_type': 'guest', 'sid': session.id})}"}
        for session in sessions
    ]
    detect_calls, route_calls = [], []

    async def fake_detect(text):
        detect_calls.append(text)
        score = 0.71 if len(detect_calls) == 1 else 0.19
        return {"score": score, "threshold": 0.5, "label": "AI" if score >= 0.5 else "HUMAN",
                "model_name": "fixture", "score_type": "probability"}

    async def fake_router(text):
        route_calls.append(text)
        return json.dumps(engine_tests.response()).encode()

    monkeypatch.setattr(repre_guard_client, "detect", fake_detect)
    monkeypatch.setattr(repre_guard_client, "route_evidence", fake_router)
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db_session)
    monkeypatch.setattr(app.state, "evidence_engine", ready_engine, raising=False)
    # Inject the fixture engine directly so the test does not load any configured runtime assets.
    return TestClient(app), headers, detect_calls, route_calls


def detect(client, headers, text):
    request_headers = {**headers, "Idempotency-Key": str(uuid4())}
    result = client.post("/api/v1/detect", headers=request_headers, json={"text": text})
    assert result.status_code == 200, result.text
    return result.json(), request_headers


def paragraph_url(detection, index):
    return f"/api/v1/detections/{detection['detectionId']}/paragraphs/para-{index}/evidence"


def test_chinese_paragraph_http_preserves_saved_detection_and_has_no_reference(scan_client, db_session, monkeypatch):
    client, (owner, _), detect_calls, route_calls = scan_client

    async def chinese_router(text):
        route_calls.append(text)
        response = engine_tests.response()
        response["route"]["language"] = "zh"
        return json.dumps(response).encode()

    monkeypatch.setattr(repre_guard_client, "route_evidence", chinese_router)
    prefix = LONG_TEXT + "\n"
    paragraph = "".join(LIBRARY_SENTENCES)
    text = prefix + paragraph
    detection, key = detect(client, owner, text)
    before_calls = list(detect_calls)
    before_usage = db_session.scalar(select(QuotaUsage.used))
    length_calls = []
    count_lengths = evidence_features.paragraph_sentence_lengths

    def observe_lengths(source, language):
        length_calls.append((source, language))
        return count_lengths(source, language)

    monkeypatch.setattr(evidence_features, "paragraph_sentence_lengths", observe_lengths)
    for _ in range(2):
        reply = client.post(paragraph_url(detection, 1), headers=owner)
        assert reply.status_code == 200, reply.text
        body = reply.json()
        assert body["sourceRange"] == {"start": len(prefix), "end": len(text)}
        assert body["route"]["language"] == "zh"
        assert body["reasons"] == ["no_applicable_reference"]
        assert body["comparisonRuleVersion"] is None
        median = body["observations"][0]
        assert (median["metric"], median["value"], median["unit"]) == (
            "sentence_length_median", 50, "effective_han_characters",
        )
        assert median["basis"]["sentenceCount"] == 5
        assert median["reference"] is median["direction"] is median["mainResultRelation"] is None

    assert client.post("/api/v1/detect", headers=key, json={"text": text}).json() == detection
    assert length_calls == [(paragraph, "zh"), (paragraph, "zh")]
    assert detect_calls == before_calls and route_calls == [text]
    assert db_session.scalar(select(QuotaUsage.used)) == before_usage


def test_real_paragraph_observations_use_exact_saved_lines_without_detector_router_or_charge(scan_client, db_session):
    client, (owner, other_guest), detect_calls, route_calls = scan_client
    paragraph = "🙂Ａlpha beta gamma. Alpha beta gamma. Delta [2]."
    separator = "\r\n \t\r"
    text = paragraph + separator + paragraph + "\n" + "filler " * 510 + "."
    detection, key = detect(client, owner, text)
    before_calls = len(detect_calls)
    before_usage = db_session.scalar(select(QuotaUsage.used))
    assert before_calls >= 2
    assert route_calls == [text]
    assert [row["id"] for row in detection["result"]["sentences"]] == ["para-0", "para-1", "para-2"]

    replies = []
    for index, start in enumerate((0, len(paragraph + separator))):
        url = paragraph_url(detection, index)
        result = client.post(url, headers=owner)
        assert result.status_code == 200, result.text
        body = result.json()
        replies.append(body)
        assert body["detectionId"] == detection["detectionId"]
        assert body["paragraphId"] == f"para-{index}"
        assert body["sourceRange"] == {"start": start, "end": start + len(paragraph)}
        assert body["route"] == {"language": "en", "domain": "news", "source": "document"}
        assert body["status"] == "complete"
        assert body["reasons"] == ["no_applicable_reference"]
        assert body["comparisonRuleVersion"] is None
        median, *phrases = body["observations"]
        assert (median["metric"], median["value"], median["unit"]) == ("sentence_length_median", 3, "words")
        assert median["basis"]["scope"] == "paragraph"
        assert median["basis"]["sentenceCount"] == 3
        assert any(
            item["value"] == 2 and [paragraph[span["start"]:span["end"]] for span in item["basis"]["offsets"]]
            == ["Ａlpha beta gamma", "Alpha beta gamma"]
            for item in phrases
        )
        assert all(item["direction"] is item["mainResultRelation"] is item["reference"] is None
                   for item in body["observations"])
        not_found = client.post(url, headers=other_guest)
        assert not_found.status_code == 404
        assert not_found.json()["code"] == "HISTORY_NOT_FOUND"
    assert replies[0]["observations"] == replies[1]["observations"]
    assert client.post("/api/v1/detect", headers=key, json={"text": text}).json() == detection

    stored = db_session.get(Detection, detection["detectionId"])
    changed = deepcopy(stored.meta_json)
    saved_segment = changed["analysis"]["sentences"][1]
    saved_segment["type"] = "human" if saved_segment["type"] == "ai" else "ai"
    stored.meta_json = changed
    db_session.commit()
    assert client.post(paragraph_url(detection, 1), headers=owner).json() == replies[1]
    assert len(detect_calls) == before_calls
    assert route_calls == [text]
    assert db_session.scalar(select(QuotaUsage.used)) == before_usage


def test_paragraph_status_distinguishes_insufficient_zero_legacy_no_route_and_partial_failure(scan_client, db_session, monkeypatch):
    client, (owner, _), _, _ = scan_client
    detection, _ = detect(client, owner, "Hi.\nFour unrelated words appear.\n2026 [2].\n" + LONG_TEXT)
    short, eligible = (client.post(paragraph_url(detection, index), headers=owner).json() for index in (0, 1))
    assert short["status"] == "partial"
    assert short["observations"][1]["value"] is None
    assert short["observations"][1]["reasons"] == ["insufficient_observations"]
    assert eligible["status"] == "complete"
    assert eligible["observations"][1]["value"] == 0
    assert eligible["observations"][1]["reasons"] == []
    no_text = client.post(paragraph_url(detection, 2), headers=owner).json()
    assert no_text["status"] == "unavailable"
    assert no_text["reasons"] == ["no_applicable_reference", "insufficient_observations"]
    assert [item["value"] for item in no_text["observations"]] == [None, None]

    def fail_sentence_lengths(*_args):
        raise RuntimeError("fixture should never reach the response")

    monkeypatch.setattr(evidence_features, "effective_sentence_lengths", fail_sentence_lengths)
    broken = client.post(paragraph_url(detection, 1), headers=owner).json()
    assert broken["status"] == "partial"
    assert broken["observations"][0]["reasons"] == ["feature_extraction_failed"]
    assert broken["observations"][1] == eligible["observations"][1]

    stored = db_session.get(Detection, detection["detectionId"])
    saved = deepcopy(stored.meta_json)
    stored.meta_json = {name: value for name, value in saved.items() if name != "evidence"}
    db_session.commit()
    missing_route = client.post(paragraph_url(detection, 1), headers=owner).json()
    assert missing_route["status"] == "unavailable"
    assert "route_unavailable" in missing_route["reasons"]
    assert missing_route["observations"] == []

    stored = db_session.get(Detection, detection["detectionId"])
    stored.meta_json = {"analysis": saved["analysis"], "evidence": saved["evidence"]}
    db_session.commit()
    invalid_source = client.post(paragraph_url(detection, 1), headers=owner).json()
    assert invalid_source["status"] == "unavailable"
    assert invalid_source["reasons"] == ["source_unavailable"]
    assert invalid_source["sourceRange"] is None


@pytest.mark.anyio
@pytest.mark.parametrize("cancel", [False, True])
async def test_paragraph_timeout_or_cancellation_keeps_worker_slot_until_thread_stops(ready_engine, monkeypatch, cancel):
    entered, release = Event(), Event()
    analyze = ready_engine._analyze_paragraph

    def slow_analyze(text, language):
        entered.set()
        assert release.wait(3)
        return analyze(text, language)

    monkeypatch.setattr(ready_engine, "_analyze_paragraph", slow_analyze)
    ready_engine.timeout_seconds = 1 if cancel else 0.05
    text = "Three original words. A second sentence."
    request = asyncio.create_task(ready_engine.run_paragraph(text, language="en"))
    try:
        assert await asyncio.to_thread(entered.wait, 1)
        if cancel:
            request.cancel()
            with pytest.raises(asyncio.CancelledError):
                await request
        else:
            assert (await request)["reasons"] == ["timeout"]
        assert (await ready_engine.run_paragraph(text, language="en"))["reasons"] == ["busy"]
    finally:
        release.set()
        await ready_engine.drain()
    ready_engine.timeout_seconds = 1
    assert (await ready_engine.run_paragraph(text, language="en"))["status"] == "complete"
