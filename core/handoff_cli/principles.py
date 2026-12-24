"""원칙 후보(R17) — 사용자가 내린 판단의 원인을 찾아 「어떤 상황이면 어떻게 행동한다」로 쓴 것을 남긴다.

**무엇이 후보인지는 모델이 정한다**(기준은 `messages._PRINCIPLE_TEST_*`). 발화마다
하나씩 올리지 않는다. 코드가 맡는 것은 셋이다: 원문과 바로 앞 조수 말을 전사에서 그대로 넣는 일, 출처가
사람 발화인지 재는 일, 거르거나 사용자가 답할 때까지 다음 저장본으로 이어 싣는 일.

**후보는 효력이 없다.** 상시 규율(`standing`)과 다르다 — 사용자가 확인해야 원칙이 되고, 원칙
문서에 쓰는 일은 이 도구 밖이다(사용자 결정 D70). 이 모듈은 원칙 문서를 읽지도 쓰지도 않는다.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import NamedTuple

from . import detail, messages, repo
from .transcript import human_utterance_uids

HEADING = "Principle Candidates"

#: 앞 조수 말의 상한. 사용자의 짧은 답(「넣어」)은 앞말이 있어야 뜻이 통한다. 조수 보고는 물음이
#: 끝에 있어 **뒤쪽**을 남긴다. 사용자 원문은 자르지 않는다.
BEFORE_LIMIT = 300

_ITEM_START_RE = re.compile(r"(?m)^(?=- \*\*P\d+\*\* — )")
_ITEM_ID_RE = re.compile(r"- \*\*(P\d+)\*\*")


def open_items(body: str) -> list[tuple[str, str]]:
    """저장본 본문에서 아직 닫히지 않은 후보를 `(번호, 글 전문)` 으로 낸다."""
    block = detail.extract_section_block(body, HEADING)
    return [(_ITEM_ID_RE.match(part).group(1), part.rstrip())
            for part in _ITEM_START_RE.split(block)[1:]]


#: 재개 화면에서 뺄 「앞 조수 말」 줄의 머리(R18 S1). 저장 언어와 재개 언어가 다를 수 있어 둘 다 건다.
_BEFORE_PREFIXES = tuple("  " + messages.msg("principle_before", lang).split(":")[0].split("(")[0]
                         for lang in ("ko", "en"))


def without_before_lines(text: str) -> str:
    """후보 글에서 「앞 조수 말」 줄만 뺀다(재개 화면용 — 저장본은 그대로). 원문 `>` 줄·문맥·원인·원칙 문장은 전부 보존한다."""
    return "\n".join(line for line in text.split("\n") if not line.startswith(_BEFORE_PREFIXES))


#: 직전 저장본을 못 읽은 저장은 번호를 **저장 시각**(이 시점부터의 초)에서 이어 매긴다. 못 읽은 저장본이
#: 어디까지 매겼는지는 알 수 없다. 시각은 앞 번호와 멀리 떨어뜨릴 뿐이고, 겹치지 않는다는 보증은
#: 되살리는 쪽(`read_open`)이 한다 — 같은 초에 두 번 저장하면 시각도 같다(리뷰 2 F3).
_SEQ_EPOCH = 1_767_225_600  # 2026-01-01T00:00:00Z


class Carried(NamedTuple):
    items: list[tuple[str, str]]  # 이어 실을 열린 후보 (번호, 글 전문)
    seq: int                      # 마지막으로 매긴 번호
    unread: dict[str, str]        # 아직 못 읽은 저장본 파일 이름 → 이유
    starts: dict[str, int]        # 같은 파일 이름 → 그것을 못 읽은 채 새 번호를 매기기 시작한 자리


def _number(front: dict) -> int:
    seq = str(front.get("principle_seq") or "")
    return int(seq) if seq.isdecimal() else 0


def _unread_starts(front: dict) -> dict[str, int]:
    """앞 저장이 「후보를 못 읽었다」고 남긴 파일 이름과 그때의 번호 시작 자리.

    토픽 폴더 밖을 가리키는 값은 버린다."""
    try:
        starts = json.loads(front.get("principle_unread") or "{}")
    except ValueError:
        return {}
    return {name: start for name, start in starts.items()
            if detail._BODY_FILE_RE.match(name) and isinstance(start, int)
            } if isinstance(starts, dict) else {}


def read_open(tdir: Path, target: str | None) -> Carried:
    """다음 저장이 이어 실을 열린 후보.

    **못 읽은 저장본을 빈 목록으로 접지 않는다**(리뷰 1 F1). 저장은 막지 않는다 — 후보 몇 건 때문에
    세션 맥락 전체를 잃는다. 대신 그 파일 이름을 `principle_unread` 로 다음 저장에 넘기고, 다음 저장이
    여기서 다시 읽어 후보를 되살린다. 깨진 바이트는 대체 문자로 읽어 바로 잇는다.

    **되살린 후보의 번호가 그사이 쓴 번호와 겹치면 되살린 쪽에 새 번호를 준다**(리뷰 2 F3). 「그사이
    쓴 번호」는 못 읽은 채 매기기 시작한 자리부터 그 저장본의 마지막 번호까지다 — 이미 닫혀 글이 안
    남은 번호도 여기 든다. 정본에 있는 번호와 겹치지 않는 번호는 그대로다.
    """
    items: dict[str, str] = {}
    clashed: list[tuple[str, str]] = []
    unread: dict[str, str] = {}
    starts: dict[str, int] = {}
    used: list[tuple[int, int]] = []  # 못 읽은 동안 쓴 번호 구간 (시작 자리, 마지막 번호]
    seq, queue, seen = 0, [(target, None)] if target else [], set()
    while queue:  # 새 저장본부터 옛 저장본으로 간다
        name, start = queue.pop(0)
        if name in seen:
            continue
        seen.add(name)
        try:
            text = (tdir / name).read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            unread[name] = f"{type(exc).__name__}: {exc.strerror or exc}"
            if start is None:  # 직전 저장본이다. 이 저장이 매길 번호가 여기서 시작한다.
                seq = start = max(0, int(repo.now_local().timestamp()) - _SEQ_EPOCH)
            starts[name] = start
            continue
        front, body = detail.parse_frontmatter(text)
        last = _number(front)
        for pid, item in open_items(body):
            number = int(pid[1:])
            last = max(last, number)
            if items.get(pid) == item:
                continue
            if pid in items or any(low < number <= high for low, high in used):
                clashed.append((pid, item))
            else:
                items[pid] = item
        seq = max(seq, last)
        for older, older_start in _unread_starts(front).items():
            used.append((older_start, last))
            # 또 못 읽으면 지금까지 거친 저장본의 번호가 모두 「그사이 쓴 번호」가 된다.
            queue.append((older, older_start if start is None else min(start, older_start)))
    for pid, item in clashed:
        seq += 1
        items[f"P{seq}"] = item.replace(f"**{pid}**", f"**P{seq}**", 1)
    return Carried(sorted(items.items(), key=lambda kv: int(kv[0][1:])), seq, unread, starts)


def _sources(entry: dict, rows: dict, human: set[str], label: str) -> tuple[list[str], list[dict]]:
    """항목의 출처 UID 와 위반. 사람이 친 발화만 출처가 된다(결정·상시 규율과 같은 집합)."""
    raw = entry.get("source")
    raw = [raw] if isinstance(raw, str) else raw if isinstance(raw, list) else []
    uids = list(dict.fromkeys(str(u).strip() for u in raw if str(u).strip()))
    if not uids:
        return [], [{"code": "principle_source_missing", "uid": label,
                     "found": "사용자 발화 출처가 없다"}]
    problems = []
    for uid in uids:
        if uid in human:
            continue
        row = rows.get(uid)
        problems.append({"code": ("principle_source_unknown" if row is None
                                  else "principle_source_textless"
                                  if row.get("kind") == "user" and row.get("textless")
                                  else "principle_source_not_human"),
                         "uid": label, "found": uid})
    return uids, problems


def _entries(payload: dict, key: str) -> tuple[list, list[dict]]:
    raw = payload.get(key)
    if raw is None:
        return [], []
    if not isinstance(raw, list):
        return [], [{"code": "principle_malformed", "uid": key, "found": "배열이 아니다"}]
    return raw, []


def _before_line(row: dict, lang: str) -> str:
    before = detail.sanitize_line(row.get("before"))
    if not before:
        return messages.msg("principle_before_none", lang)
    if len(before) <= BEFORE_LIMIT:
        return messages.msg("principle_before", lang) + before
    return (messages.msg("principle_before_cut", lang, limit=BEFORE_LIMIT, total=len(before))
            + before[-BEFORE_LIMIT:])


def _render(pid: str, uids: list[str], rows: dict, context: str, cause: str, text: str,
            date: str, lang: str) -> str:
    out = [messages.msg("principle_head", lang, id=pid, uids=" · ".join(uids), date=date)]
    for uid in uids:
        out.append("  " + _before_line(rows[uid], lang))
        out += [f"  > {line}".rstrip() for line in rows[uid]["text"].splitlines()]
    out.append("  " + messages.msg("principle_context", lang) + context)
    out.append("  " + messages.msg("principle_cause", lang) + cause)
    out.append("  " + messages.msg("principle_text", lang) + text)
    return "\n".join(out)


def build(payload: dict, manifest: list[dict], carried: Carried, date: str,
          lang: str) -> tuple[str, int, list[dict]]:
    """저장할 절의 글, 마지막 번호, 위반. 어긋난 항목은 절에 넣지 않고 위반으로만 낸다.

    번호는 CLI 가 매긴다 — 델타 저장의 모델은 앞 저장이 어디까지 썼는지 모르므로, 모델이
    매기면 이어 실린 후보와 번호가 겹쳐 사용자의 「1번 넣어」가 두 후보를 가리킨다.
    """
    rows = {str(r.get("uid")): r for r in manifest}
    human = human_utterance_uids(manifest)

    closing, problems = _entries(payload, "principle_closed")
    still_open, seq = dict(carried.items), carried.seq
    closed_lines = []
    for index, entry in enumerate(closing):
        label = f"principle_closed[{index}]"
        if not isinstance(entry, dict):
            problems.append({"code": "principle_malformed", "uid": label, "found": "객체가 아니다"})
            continue
        pid = str(entry.get("id") or "").strip()
        result = detail.sanitize_line(entry.get("result"))
        uids, bad = _sources(entry, rows, human, label)
        if pid not in still_open:
            bad.append({"code": "principle_close_unknown", "uid": label, "found": pid or "(빈 값)"})
        if not result:
            bad.append({"code": "principle_result_missing", "uid": label,
                        "found": "결과 한 줄이 없다"})
        if bad:
            problems += bad
            continue
        del still_open[pid]
        closed_lines.append(messages.msg("principle_closed_line", lang, id=pid,
                                         uids=" · ".join(uids), result=result))

    # 이어받은 세션이 기준에 안 맞아 거른 후보(R17-H3). 사용자 답이 없으므로 닫힘과 따로 적고, 원칙
    # 문장과 이유를 남겨 사용자가 되짚을 수 있게 한다.
    filtering, bad = _entries(payload, "principle_filtered")
    problems += bad
    for index, entry in enumerate(filtering):
        label = f"principle_filtered[{index}]"
        if not isinstance(entry, dict):
            problems.append({"code": "principle_malformed", "uid": label, "found": "객체가 아니다"})
            continue
        pid = str(entry.get("id") or "").strip()
        result = detail.sanitize_line(entry.get("result"))
        if pid not in still_open:
            problems.append({"code": "principle_close_unknown", "uid": label, "found": pid or "(빈 값)"})
        elif not result:
            problems.append({"code": "principle_result_missing", "uid": label,
                             "found": "거른 이유 한 줄이 없다"})
        else:
            closed_lines.append(messages.msg("principle_filtered_line", lang, id=pid, result=result,
                                             text=still_open.pop(pid).splitlines()[-1].strip()))

    fresh, bad = _entries(payload, "principle_candidates")
    problems += bad
    new_items = []
    for index, entry in enumerate(fresh):
        label = f"principle_candidates[{index}]"
        if not isinstance(entry, dict):
            problems.append({"code": "principle_malformed", "uid": label, "found": "객체가 아니다"})
            continue
        uids, bad = _sources(entry, rows, human, label)
        text = detail.sanitize_line(entry.get("interpretation"))
        context = detail.sanitize_line(entry.get("context"))
        if not text:
            bad.append({"code": "principle_text_missing", "uid": label,
                        "found": "interpretation(원칙으로 넣을 문장)이 없다"})
        if not context:
            bad.append({"code": "principle_context_missing", "uid": label,
                        "found": "context(무엇을 두고 한 말인가)가 없다"})
        cause = detail.sanitize_line(entry.get("cause"))
        if not cause:
            bad.append({"code": "principle_cause_missing", "uid": label,
                        "found": "cause(사용자가 그 판단을 내린 원인)가 없다"})
        if bad:
            problems += bad
            continue
        seq += 1
        new_items.append(_render(f"P{seq}", uids, rows, context, cause, text, date, lang))

    parts = closed_lines + list(still_open.values()) + new_items
    # 못 읽은 저장본은 되살릴 때까지 저장마다 절에 남는다.
    parts = [messages.msg("principle_unread", lang, path=name, reason=detail.sanitize_line(reason))
             for name, reason in carried.unread.items()] + parts
    if payload.get("principle_candidates") is None:
        parts.insert(0, messages.msg("principle_unjudged", lang))
    elif not parts:
        parts.append(messages.msg("principle_none", lang))
    return "\n".join(parts), seq, problems
