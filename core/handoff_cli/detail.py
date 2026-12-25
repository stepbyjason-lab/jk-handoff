"""토픽 상세 본문 · LATEST.md · INDEX.md (프로젝트 정본).

라이브 동작 보존(단계1 보존표): Body Template 19헤딩(절 15 + CLI 데이터 블록 4), detail frontmatter 키
(status 만 4-value 로 확장), 동시저장 보존, orphan 감지, INDEX 재생성 우선순위
(status·summary·date precedence, archive suggested 무자동이동), LATEST 포인터
표준/레거시 변형 독해.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime
from pathlib import Path

from . import atomicio, messages, status as status_mod

__all__ = [
    "STANDING_FULL_ID_RE",
    "CONFIRMATION_TS_RE",
    "topic_dir",
    "parse_frontmatter",
    "parse_standing_exclusions",
    "parse_standing_confirmation_doc",
    "normalize_target_body",
    "parse_latest_target",
    "read_latest_target",
    "detail_filename",
    "assemble_body",
    "write_detail",
    "write_latest",
    "scan_topics",
    "regenerate_index",
    "detect_orphan",
    "TopicSummary",
]

STANDING_FULL_ID_RE = re.compile(r"^[\w][\w.\-]*-S\d+\Z")
CONFIRMATION_TS_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d{1,9})?)?(?:Z|[+-]\d{2}:?\d{2})?\Z",
    re.ASCII,
)
_CONFIRMATION_FENCE_RE = re.compile(
    r"(?ms)^```(?:json[ \t]+)?handoff-standing-confirmation[ \t]*\r?\n(.*?)\r?\n```[ \t]*$"
)
_CONFIRMATION_DECISIONS = frozenset({"exclude", "keep", "unconfirmed"})

_BODY_FILE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-\d{6}-[0-9a-f]{8}\.md$")
_LATEST_ARROW_RE = re.compile(r"#\s*LATEST\s*(?:->|→)\s*(\S+)")
_LATEST_LINK_RE = re.compile(r"\[([^\]]+\.md)\]\(([^)]+\.md)\)")


def handoff_root(root: str) -> Path:
    return Path(root) / ".handoff"


def topic_dir(root: str, topic: str, archived: bool = False) -> Path:
    base = handoff_root(root)
    if archived:
        return base / "archived" / topic
    return base / topic


def parse_frontmatter(text: str) -> tuple[dict, str]:
    """`--- ... ---` frontmatter 를 단순 `key: value` 로 파싱. (yaml 의존 없음.)"""
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end == -1:
        return {}, text
    block = text[3:end].strip("\n")
    body = text[end + 4 :].lstrip("\n")
    data: dict = {}
    for line in block.splitlines():
        if ":" in line and not line.lstrip().startswith("#"):
            key, _, value = line.partition(":")
            data[key.strip()] = value.strip()
    return data, body


def normalize_target_body(raw: object, expected_topic: str) -> tuple[str | None, str | None]:
    """확인 대상 본문 경로를 `<filename>.md` 로 정규화한다.

    허용 입력은 순수 본문 파일명(`<filename>.md`) 또는 현재 토픽의 정확한 저장소 상대경로
    (`.handoff/<topic>/<filename>.md`, 선두 `./` 및 역슬래시 허용)뿐이다. 다른 토픽 경로·
    상위 경로(`..`)·절대경로·비본문 파일명은 불일치로 거부한다.
    """
    if not isinstance(raw, str) or not raw.strip():
        return None, "missing_field"
    val = raw.strip()
    if val.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", val):
        return None, "target_body_mismatch"
    norm = val.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    if not norm or "//" in norm:
        return None, "target_body_mismatch"
    parts = norm.split("/")
    if any(part in (".", "..") for part in parts):
        return None, "target_body_mismatch"
    if len(parts) == 1:
        return (parts[0], None) if _BODY_FILE_RE.fullmatch(parts[0]) else (None, "target_body_mismatch")
    if (len(parts) == 3 and parts[0] == ".handoff"
            and parts[1] == expected_topic and _BODY_FILE_RE.fullmatch(parts[2])):
        return parts[2], None
    return None, "target_body_mismatch"


def parse_standing_exclusions(front_or_text: dict | str) -> list[dict]:
    """저장본 전문 또는 frontmatter dict 에서 적용된 상시 규율 제외 기록을 읽는다."""
    front = parse_frontmatter(front_or_text)[0] if isinstance(front_or_text, str) else front_or_text
    if not isinstance(front, dict):
        return []
    raw = front.get("standing_exclusions")
    if not raw or raw == "null":
        return []
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return []
    if not isinstance(parsed, list):
        return []
    return [dict(item) for item in parsed
            if isinstance(item, dict) and isinstance(item.get("id"), str)]


def _no_dup_object_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """확인 문서 JSON 객체 안의 중복 키를 파싱 단계에서 거부한다."""
    obj: dict[str, object] = {}
    for key, val in pairs:
        if key in obj:
            raise ValueError(f"duplicate JSON key: {key}")
        obj[key] = val
    return obj


def parse_standing_confirmation_doc(text: str) -> tuple[dict[str, dict] | None, str | None]:
    """확인 문서(`.json` 또는 `.md` 내 `handoff-standing-confirmation` JSON 블록)에서
    전체 ID 별 사용자 발화 확인 범위를 판독한다."""
    if not isinstance(text, str) or not text.strip():
        return None, "ambiguous_confirmation"
    fenced = _CONFIRMATION_FENCE_RE.findall(text)
    blocks: list = []
    if fenced:
        for chunk in fenced:
            try:
                loaded = json.loads(chunk, object_pairs_hook=_no_dup_object_pairs)
            except ValueError:
                return None, "ambiguous_confirmation"
            if isinstance(loaded, list):
                blocks.extend(loaded)
            elif isinstance(loaded, dict):
                if isinstance(loaded.get("confirmations"), list):
                    blocks.extend(loaded["confirmations"])
                else:
                    blocks.append(loaded)
            else:
                return None, "ambiguous_confirmation"
    else:
        stripped = text.strip()
        if not stripped.startswith(("{", "[")):
            return None, "ambiguous_confirmation"
        try:
            loaded = json.loads(stripped, object_pairs_hook=_no_dup_object_pairs)
        except ValueError:
            return None, "ambiguous_confirmation"
        if isinstance(loaded, list):
            blocks = loaded
        elif isinstance(loaded, dict):
            if isinstance(loaded.get("confirmations"), list):
                blocks = loaded["confirmations"]
            elif "items" in loaded:
                blocks = [loaded]
            else:
                return None, "ambiguous_confirmation"
        else:
            return None, "ambiguous_confirmation"

    if not blocks:
        return None, "ambiguous_confirmation"

    out: dict[str, dict] = {}
    for blk in blocks:
        if not isinstance(blk, dict):
            return None, "ambiguous_confirmation"
        req_keys = ("project", "topic", "target_body", "utterance", "utterance_at")
        if any(not isinstance(blk.get(k), str) or not blk[k].strip() for k in req_keys):
            return None, "ambiguous_confirmation"
        utterance_at = blk["utterance_at"].strip()
        if not CONFIRMATION_TS_RE.fullmatch(utterance_at):
            return None, "ambiguous_confirmation"
        session_val = blk.get("session_id")
        if session_val is not None and not isinstance(session_val, str):
            return None, "ambiguous_confirmation"
        items_raw = blk.get("items")
        pairs: list[tuple[object, object]] = []
        if isinstance(items_raw, dict):
            pairs = list(items_raw.items())
        elif isinstance(items_raw, list):
            for elem in items_raw:
                if not isinstance(elem, dict):
                    return None, "ambiguous_confirmation"
                pairs.append((elem.get("id"), elem.get("decision")))
        else:
            return None, "ambiguous_confirmation"
        if not pairs:
            return None, "ambiguous_confirmation"
        for raw_id, raw_dec in pairs:
            if not isinstance(raw_id, str) or not STANDING_FULL_ID_RE.fullmatch(raw_id.strip()):
                return None, "ambiguous_confirmation"
            full_id = raw_id.strip()
            if full_id in out:
                return None, "ambiguous_confirmation"
            dec = raw_dec.strip() if isinstance(raw_dec, str) else ""
            decision = dec if dec in _CONFIRMATION_DECISIONS else "ambiguous"
            out[full_id] = {
                "id": full_id,
                "decision": decision,
                "project": blk["project"].strip(),
                "topic": blk["topic"].strip(),
                "target_body": blk["target_body"].strip(),
                "utterance": blk["utterance"].replace("\r\n", "\n"),
                "utterance_at": utterance_at,
                "session_id": (session_val or "").strip(),
            }
    return (out, None) if out else (None, "ambiguous_confirmation")


def parse_latest_target(text: str) -> str | None:
    """이미 읽은 ``LATEST.md`` 본문에서 포인터 대상만 뽑는다.

    스냅샷 판독자가 같은 파일을 다시 읽지 않도록 파일 I/O와 기존 포인터 문법 판독을
    분리한다. 포인터가 없으면(레거시 본문형) ``None``이다.
    """
    arrow = _LATEST_ARROW_RE.search(text)
    if arrow:
        cand = arrow.group(1).strip()
        if cand.endswith(".md") and not cand.startswith("["):
            return Path(cand).name
    link = _LATEST_LINK_RE.search(text)
    if link:
        return Path(link.group(2)).name
    return None


def read_latest_target(tdir: Path) -> str | None:
    """LATEST.md 가 가리키는 본문 파일명을 돌려준다.

    표준(`# LATEST -> file.md`), 화살표(`→`), 레거시 링크(`→ [f.md](f.md)`) 모두
    독해. 포인터가 없으면(레거시 본문형) None.
    """
    latest = tdir / "LATEST.md"
    if not latest.exists():
        return None
    try:
        text = latest.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None
    return parse_latest_target(text)


def detail_filename(now: datetime, existing: set[str]) -> str:
    """`YYYY-MM-DD-HHMMSS-<uuid8>.md`. 충돌 시 새 UUID 로 재시도."""
    stamp = now.strftime("%Y-%m-%d-%H%M%S")
    while True:
        suffix = uuid.uuid4().hex[:8]
        name = f"{stamp}-{suffix}.md"
        if name not in existing:
            return name


def defuse_boundary_lines(text: str) -> str:
    """줄머리가 절·블록 경계로 오인될 줄을 인용(`> `)으로 감싼다. **글자는 지우지 않는다.**

    산문에 `## Decisions` 를 쓰면 **그 세션의 결정이 통째로 사라진다.** 실측(2026-08-21):
    가짜 헤딩이 생겨 `extract_section_block("Decisions")` 이 그 뒤를 읽었고, 진짜 결정 절은
    안 읽혔으며, 저장은 `ok: True` 로 통과했다. 이 프로젝트는 핸드오프 구조 자체를 다루므로
    그런 산문이 자주 나온다 — 우연히 안 났을 뿐이다.

    **들여쓰기로는 못 막는다** — 추출기가 `line.strip()` 으로 보기 때문이다. 인용부호를
    붙이면 추출기에 안 걸리고, 마크다운에서는 원문이 그대로 보인다. `Recent Dialogue` 가
    이미 같은 방식으로 안전했다(그래서 대화 꼬리에서는 이 사고가 한 번도 안 났다).

    `### ` 로 시작하는 교훈·사고 ID 헤딩은 건드리지 않는다 — 그건 절 경계가 아니다.
    """
    return "\n".join(
        f"> {line}" if line.lstrip().startswith(("## ", "━━━")) else line
        for line in (text or "").splitlines())


def _section(value: str | None, empty: str) -> str:
    value = (value or "").strip()
    # 어댑터 산문이 들어오는 유일한 관문이다 — 경계 방어를 여기 한 곳에 둔다.
    return defuse_boundary_lines(value) if value else empty


#: `## Utterance Ledger` 의 `담긴 곳` 으로 쓸 수 있는 값. 절 이름이거나 「없음」이다.
#: `Git State`·`Files Touched`·`Utterance Ledger` 는 CLI 가 만드는 데이터라 목적지가 아니다.
LEDGER_DESTINATIONS = (
    "Intent And Purpose", "Done", "Open", "Failed Attempts", "Not Tried Yet",
    "Blockers And Questions", "Decisions", "Unapproved Proposals",
    "Exact Next Step", "Verification", "Incidents", "Lessons",
    "Standing Directives",
)

#: 사고를 **무엇이 잡았나**. 닫힌 집합인 이유는 관계 토큰과 같다 — 자유 서술이면
#: 세지 못하고, 세지 못하면 「검증 절차가 실제로 무엇을 잡나」에 답할 수 없다.
#: 실측(2026-08-18 한 세션): 자체검증 0 · 외부리뷰 15 · 사용자지적 4.
INCIDENT_CATCHERS = ("자체검증", "테스트", "외부리뷰", "사용자지적", "운영중")

#: 목적지 없음 — 이 발화가 남길 내용이 없었다는 좁은 주장.
LEDGER_NONE = "없음"


def render_ledger(rows: list, lang: str = "ko", unavailable: bool = False) -> str:
    """처분 대장을 마크다운 표로 렌더한다. 밀도 줄은 CLI 가 따로 얹는다.

    **어댑터는 배열을 넘기고 표는 CLI 가 만든다.** 마크다운을 넘겨받아 정규식으로 파싱했더니
    형식 사고가 반복됐다(표만 검사하는 검사가 목록 형식에서 안 돌던 일, 앵커 수로 뭉침을
    잡으려다 헛짚은 일). 구조로 받으면 검사가 전부 dict 연산이 된다.

    `unavailable` 은 세션 값은 있었는데 전사를 못 찾았거나 못 읽은 저장이다. 행이 0건인
    대장(델타 구간에 새 발화가 없음)과 **다른 문구**를 싣는다 — 재개가 그 문구로 대장
    없음을 가른다(R9-H2).
    """
    if not rows:
        return messages.msg("ledger_transcript_unavailable" if unavailable
                            else "ledger_empty", lang)
    out = ["| UID | 누구 | 지문 | 담긴 곳 | 무엇이 남았나 |", "|---|---|---|---|---|"]
    for row in rows:
        uid = str(row.get("uid", "")).strip()
        excerpt = " ".join(str(row.get("excerpt", "")).split()).replace("|", "\\|")
        section = str(row.get("section", "")).strip()
        note = " ".join(str(row.get("note", "")).split()).replace("|", "\\|")
        out.append(f"| {uid} | {_who(row.get('kind'))} | {excerpt} | {section} "
                   f"| {note or '—'} |")
    return "\n".join(out)


#: 사람이 친 발화는 **빈칸**이다. 대부분이 사람 발화라 라벨을 채우면 표가 그 글자로
#: 덮이고 정작 다른 것이 안 보인다 — 빈칸이 기본값이고 예외만 이름을 갖는다.
_LEDGER_WHO = {"peer": "다른 세션", "system": "하네스"}


def _who(kind) -> str:
    """대장 표에 신분을 싣는다. **지문으로 신분을 읽게 두지 않는다.**

    저장본 문면에 신분 열이 없어서, 다른 세션이 보낸 발화는 지문 접두(`[이름] `)로만
    구별됐다. 그것은 본문에 기댄 구별이라 지문을 읽기 좋게 다듬는 순간 사라진다 —
    같은 이유로 대장 산출에서는 `kind` 를 따로 낸다. 하네스 래퍼도 같은 처지였다.
    """
    return _LEDGER_WHO.get(kind or "user", "")


#: frontmatter·마크다운 구조를 만드는 문자들(유니코드 줄 구분자 포함). 어댑터 값에 들어오면 제거한다.
_STRUCTURE_CHARS = str.maketrans({c: " " for c in "\r\n\t\v\f\x00\x1c\x1d\x1e\x85\u2028\u2029"})


def sanitize_line(value) -> str:
    """어댑터가 준 문자열을 **한 줄로** 정규화한다 (기획 §8 경계 세탁).

    지금까지 나온 결함 다수가 뿌리 하나였다: 어댑터 문자열을 마크다운·frontmatter 로
    직렬화한 뒤 **다시 구조로 파싱**한다. 개행 하나가 그때마다 새 구조를 만들었다 —
    `note` 로 가짜 규율을 위조했고, 접었더니 `target` 으로 재발했고, `id` 개행은
    **frontmatter 에 새 줄을 만들어 `schema_demoted: true` 를 `false` 로 덮었다.**

    필드마다 접는 방식은 두더지잡기라 **경계에서 한 번만** 세탁한다. 값을 거부하지 않고
    무해화만 한다 — 거부는 게이트의 일이고, 여기는 렌더가 구조를 배신하지 않게 하는 자리다.
    """
    return " ".join(str(value if value is not None else "").translate(
        _STRUCTURE_CHARS).split())


def sanitize_frontmatter_value(value) -> str:
    """frontmatter 한 줄에 실릴 값. 구분자(`,`·`:`)까지 뺀다.

    `schema_problems` 는 `code:uid, code:uid` 로 직렬화되므로, uid 에 콤마·콜론이 있으면
    읽는 쪽이 **가짜 코드를 읽는다**(실측: ID 에 콤마를 심어 오염 코드를 주입해
    상시 규율 격리 판정을 뒤집었다).
    """
    return sanitize_line(value).replace(",", " ").replace(":", " ").strip()


#: 권한 인용의 출처 경계(R14-H1 S6). 저장이 상시 규율·다음 행동의 근거 인용에서 **출처마다**
#: 원문 줄 앞에 한 줄씩 남기고, 재개는 이 줄로만 같은 발화(UID 와 원문이 둘 다 같은 것)를
#: 가른다. 경계 없이 이어 붙인 인용을 재개 시점에 판독으로 가르면 UID 충돌·앞줄 일치 같은
#: 경우가 하나 닫힐 때마다 다음 경우가 남았다(저자게이트 1 `APPROACH_STOP`). 마크다운에서는
#: 보이지 않는 주석이고, 재개 지시에는 실리지 않는다.
QUOTE_MARK = "<!-- handoff:quote {uid} -->"
_QUOTE_MARK_RE = re.compile(r"<!-- handoff:quote (.+) -->")


def quote_mark_uid(line: str, indent: str = "") -> str | None:
    """`indent` 들여쓰기의 출처 경계 줄이면 그 UID, 아니면 `None`."""
    if not line.startswith(indent):
        return None
    match = _QUOTE_MARK_RE.fullmatch(line[len(indent):])
    return match.group(1) if match else None


def render_decisions(entries: list, quotes: dict, lang: str = "ko",
                     bounded: bool = False) -> str:
    """결정을 **인용(권위) + 해석(비권위)** 으로 렌더한다.

    **모델은 인용문도 주체도 쓰지 않는다.** UID 만 가리키고, 인용은 CLI 가 대장 원문에서
    넣고 주체는 `source` 유무에서 파생한다. 그래서 「사용자가 정한 것」을 chair 것으로,
    또는 그 반대로 적는 일이 **필드 자체가 없어서** 불가능해진다.

    거짓 해석을 막지는 못한다(의미는 기계가 못 본다). 대신 **바로 위 인용이 반박**하게 놓아
    읽는 순간 걸리게 한다 — 이 부류에서 그것이 정직한 최선이다.

    `bounded` 는 상시 규율에만 켠다 — 출처마다 원문 앞에 경계 줄(`QUOTE_MARK`)을 남긴다
    (R14-H1 S6). 결정 절은 권한 블록에 실리지 않으므로 형식을 바꾸지 않는다.
    """
    if not entries:
        return ""
    out = []
    for e in entries:
        # 기획 §8 — **렌더에 들어가는 모든 어댑터 값을 한 줄로 세탁한다.** 필드별로
        # 접으면 접지 않은 필드로 같은 위조가 재발한다(note → target 실측).
        uids = [sanitize_line(u) for u in (e.get("source") or []) if sanitize_line(u)]
        actor = "user" if uids else "chair"
        head = f"- **{sanitize_line(e.get('id'))}**"
        if uids:
            head += f" — 출처: {' · '.join(uids)} · {actor}"
        else:
            head += f" — 출처: {actor}(미승인)"
        rels = e.get("relations") or []
        if rels:
            head += " (" + ", ".join(
                f"{sanitize_line(r.get('token'))}: {sanitize_line(r.get('target'))}"
                + (f", {sanitize_line(r['note'])}" if r.get("note") else "")
                for r in rels) + ")"
        out.append(head)
        for uid in uids:
            if bounded:
                out.append("  " + QUOTE_MARK.format(uid=uid))
            for line in (quotes.get(uid) or "").splitlines() or [""]:
                out.append(f"  > {line}".rstrip())
        interp = sanitize_line(e.get("interpretation"))
        out.append(f"  {messages.msg('decision_interp_prefix', lang)}{interp}")
    return "\n".join(out)


#: 대화 꼬리 한 건의 상한(유니코드 코드포인트 수, R14-H1 §4-a 사용자 결정). **사용자 발화는
#: 자르지 않는다** — 꼬리가 「직전 대화의 육성」이라 방향과 어조가 거기서 온다. 조수 응답과
#: 다른 세션 메시지는 따로 둔다: 실측 2026-10-24 조수 16건 평균 1,332 B · 최대 3,200 B,
#: 다른 세션 5건 434~4,454 B.
#:
#: **상한은 재개 지시를 그릴 때만 적용한다**(`cap_dialogue_block`). 저장본 본문에는 원문을
#: 그대로 남긴다 — 저장할 때 자르면 그 기록이 영구히 빠진다(2026-11-16 사고).
#:
#: 조수는 60자로 표시하고, 다른 세션은 발신자와 첫 줄을 남긴다(첫 줄 추가 글자 상한 없음, R18 F4 확정).
#: 출력이 62 KiB(63,488 B) 예산을 넘으면 오래된 조수부터 다른 세션 순으로 생략하며 사용자 발화와 원칙 후보는 남긴다.
DIALOGUE_ASSISTANT_LIMIT = 60
#: 다른 세션 메시지 식별용 표식(발신자+첫 줄만 보존; 글자 수 상한이 아니다).
DIALOGUE_PEER_FIRST_LINE = "peer-first-line"


def _dialogue_label(row: dict, lang: str) -> str:
    """꼬리 한 건의 라벨. 다른 세션 메시지는 `사용자` 로 찍지 않는다(S3)."""
    if row.get("role") == "assistant":
        return messages.msg("dialogue_assistant_label", lang)
    if row.get("role") != "user":
        return messages.msg("dialogue_unknown_label", lang)
    if row.get("kind") == "peer":
        sender = sanitize_line(row.get("sender"))
        return (messages.msg("dialogue_peer_label", lang, sender=sender) if sender
                else messages.msg("dialogue_peer_unknown_label", lang))
    if row.get("kind") == "system":
        return messages.msg("dialogue_system_label", lang)
    return messages.msg("dialogue_user_label", lang)


def _dialogue_label_limit(line: str) -> int | str | None:
    """저장본 꼬리의 라벨 줄(`**라벨**`)이 상한을 받는 건이면 그 상한, 아니면 `None`.

    저장 언어와 재개 언어가 다를 수 있으므로 지원 언어 전부의 라벨과 대조한다. 사용자 라벨과
    라벨이 아닌 줄은 `None` 이다. 다른 세션 메시지를 `사용자` 로 찍던 옛 본문(R14-H1 전)의
    그 건은 사용자 발화와 가를 길이 없으므로 자르지 않는다 — 판독으로 추측하지 않는다.
    """
    match = re.fullmatch(r"\*\*(.+)\*\*", line)
    if not match:
        return None
    label = match.group(1)
    for lang in messages.SUPPORTED_LANGS:
        if label == messages.msg("dialogue_assistant_label", lang):
            return DIALOGUE_ASSISTANT_LIMIT
        prefix = messages.msg("dialogue_peer_label", lang, sender="\0").split("\0", 1)[0]
        if (label == messages.msg("dialogue_peer_unknown_label", lang)
                or label.startswith(prefix)):
            return DIALOGUE_PEER_FIRST_LINE
    return None


def cap_dialogue_block(block: str, lang: str = "ko") -> str:
    """재개 지시에 싣는 꼬리 — 조수 응답·다른 세션 메시지 한 건을 상한까지 자른다(R14-H1 S2).

    저장본의 `Recent Dialogue` 절 글을 받아, 상한을 넘는 건만 상한까지 남기고 인용 밖 한 줄에
    잘렸다는 사실과 원래 길이(저장본에 실린 원문의 코드포인트 수)를 적는다. 그 밖의 줄(절
    머리 안내·사용자 발화·라벨·빈 줄)은 바이트까지 그대로 둔다.

    이미 상한까지 잘려 저장된 본문(저자게이트 1 판본)의 건은 상한을 넘지 않으면 다시
    자르지 않고, 본문에 있던 잘림 표식 줄도 그대로 지나간다 — 표식을 겹쳐 붙이지 않는다.
    상한이 그때보다 낮아져(R16 500 → 150) 다시 잘라야 하면, 옛 표식을 새 표식 하나로
    갈아 끼운다. 원래 길이는 옛 표식이 적은 값이다 — 잘린 본문 길이가 원래 길이가 아니다.
    """
    if not block:
        return block
    lines = block.split("\n")
    out: list[str] = []
    i = 0
    while i < len(lines):
        limit = _dialogue_label_limit(lines[i])
        out.append(lines[i])
        i += 1
        if limit is None:
            continue
        end = i
        while end < len(lines) and lines[end].startswith(">"):
            end += 1
        quoted = lines[i:end]
        text = "\n".join(line[2:] if line.startswith("> ") else line[1:] for line in quoted)
        if limit == DIALOGUE_PEER_FIRST_LINE and quoted:
            # 발신자 라벨은 위에서 보존하고 본문은 첫 줄만 남긴다.
            out.append(quoted[0])
            if len(quoted) > 1:
                total = len(text)
                earlier = _truncated_total(lines[end]) if end < len(lines) else None
                if earlier is not None:
                    total = earlier
                    end += 1
                out.append(messages.msg("dialogue_truncated", lang, total=total, limit=len(text.split("\n", 1)[0])))
            i = end
            continue
        if len(text) > limit:
            total = len(text)
            earlier = _truncated_total(lines[end]) if end < len(lines) else None
            if earlier is not None:
                total = earlier
                end += 1          # 옛 표식은 아래 새 표식으로 갈아 끼운다
            out.extend(f"> {line}".rstrip() for line in text[:limit].splitlines() or [""])
            out.append(messages.msg("dialogue_truncated", lang, total=total, limit=limit))
        else:
            out.extend(quoted)
        i = end
    return "\n".join(out)


def _truncated_total(line: str) -> int | None:
    """줄이 잘림 표식(지원 언어 어느 것이든)이면 거기 적힌 원래 길이, 아니면 `None`."""
    for lang in messages.SUPPORTED_LANGS:
        pattern = re.escape(messages.msg("dialogue_truncated", lang, total="\0", limit="\1"))
        pattern = pattern.replace("\0", r"(\d+)").replace("\1", r"\d+")
        match = re.fullmatch(pattern, line)
        if match:
            return int(match.group(1))
    return None


def _peer_body(row: dict) -> str:
    """수집 단계가 붙인 보낸 쪽 접두(`[이름] `)를 뗀다 — 이름은 라벨이 싣는다.

    접두는 대장 지문을 위해 수집 단계가 만든 것이다(`transcript._peer_text` ·
    `_codex_peer_text`). Claude 판독은 이름이 없으면 `from` 주소를(그 값이 `sender` 다), 둘 다
    없으면 「다른 세션」을 접두로 쓰므로 둘 다 뗀다. 접두가 없으면(봉투를 못 가른 원본) 그대로 둔다.
    """
    text = str(row.get("text", ""))
    for who in (row.get("sender"), "다른 세션"):
        if who and text.startswith(f"[{who}]"):
            return text[len(who) + 2:].lstrip(" ")
    return text


def render_dialogue(rows: list, lang: str = "ko") -> str:
    """`Recent Dialogue` — 대화 꼬리 원문. CLI 가 트랜스크립트에서 뽑아 그대로 넣는다.

    자동압축 분석(2026-08-18)에서 가져온 부품: 압축이 97% 를 버리고도 자연스러운 이유는
    요약 옆에 최근 대화 **원문**이 붙어 있어서다. 모델이 옮겨 적지 않으므로(D-8 과 같은
    원리) 생성 토큰 0, 변형 사고도 구조적으로 없다.

    **저장본에는 어느 건도 자르지 않는다.** 조수 응답·다른 세션 메시지의 상한은 재개 지시를
    그릴 때 `cap_dialogue_block` 이 적용한다(R14-H1 S2).
    """
    if not rows:
        return messages.msg("dialogue_empty", lang)
    out = []
    for row in rows:
        text = (_peer_body(row) if row.get("role") == "user" and row.get("kind") == "peer"
                else str(row.get("text", "")))
        out.append(f"**{_dialogue_label(row, lang)}**")
        for line in text.splitlines() or [""]:
            out.append(f"> {line}".rstrip())
        out.append("")
    return "\n".join(out).rstrip()


def recap_partition(ledger: list, dialogue: list) -> tuple[list[str], list[str]]:
    """대장 UID를 ``(요약 대상, 꼬리 수록)`` 두 목록으로 정확히 가른다.

    **잇지 않는다.** 꼬리 행은 대장 행과 같은 객체라 사람 발화면 `uid` 를 그대로 갖는다
    (`transcript.read_session`). 앞 판들은 둘을 따로 읽어 사후에 이었고, 그 잇기가 이
    라운드에서 여덟 번 터졌다 — 텍스트로 맞추다 짧은 발화가 접두로 오탐돼 409건이
    사라졌고, 구간으로 잘라 창 밖 발화가 또 사라졌고, 그 수리가 문면·계약·시험을 차례로
    어긋냈다. 이을 것이 없으면 그 자리가 없다.

    앞 판은 여기서 요약 목록만 내고 저장 문면에는 개수만 남겼다. 같은 개수의 다른 UID
    집합을 구별할 수 없었으므로, 이제 꼬리에 실린 **대장 UID 목록**도 함께 낸다. 이 목록은
    대장과의 교집합만이므로 `since` 앞의 꼬리 행이 섞여도 저장 대장 밖 UID는 기록하지 않는다.

    꼬리에 대장 `uid` 가 하나도 없으면 전 대장이 요약 몫이다 — 틀린 대상을 빼면 통째로
    사라지므로, 모르면 아무것도 빼지 않는다.
    """
    ledger_uids = [str(row.get("uid")) for row in ledger if row.get("uid")]
    dialogue_uids = {str(row.get("uid")) for row in dialogue if row.get("uid")}
    carried_uids = [uid for uid in ledger_uids if uid in dialogue_uids]
    carried = set(carried_uids)
    recap_uids = [uid for uid in ledger_uids if uid not in carried]
    return recap_uids, carried_uids


def recap_span(ledger: list, dialogue: list) -> list[str]:
    """요약이 덮어야 할 UID 목록. exact partition 정본의 호환 표면이다."""
    return recap_partition(ledger, dialogue)[0]


def assemble_body(meta: dict, sections: dict, files_touched: list, created_human: str,
                  lang: str = "ko", ledger: list | None = None,
                  dialogue: list | None = None, ledger_unavailable: bool = False) -> str:
    """라이브 Body Template 19헤딩을 바이트 결정적으로 조립한다.

    **15개는 어댑터가 채우는 절**이고, 넷(`Git State`·`Files Touched`·`Utterance Ledger`·
    `Recent Dialogue`)은 **CLI 가 만드는 데이터 블록**이다. 헤딩·frontmatter 키·파일명 규칙은
    언어 무관 불변 — 번역 대상은 각 절의 기본값(placeholder)·고정 주석 줄·Git State 라인·
    빈 값 문구뿐이다.

    말미는 **맥락 전달 묶음**(R8, 사용자 제안 2026-08-18)이다:
    `Session Recap`(목표 1줄 + 대장 전체 왕복 요약) → `Standing Directives` →
    `Exact Next Step` → `Recent Dialogue`. 자동압축의 주입 구조(요약 → 원문 꼬리 → 이어서
    작업)를 같은 자리에 재현한다 — 모델의 문서 기억은 U자(양끝 강, 가운데 약)라 행동
    지시와 육성이 맨 끝에 있어야 최신 효과를 탄다.
    """
    git = meta["git"]
    if git["is_git"]:
        branch = git["branch"] or "null"
        commit = git["commit"] or "null"
        if git["dirty"]:
            tree = messages.msg("git_state_dirty", lang, count=git["dirty_count"])
        else:
            tree = messages.msg("git_state_clean", lang)
        git_line = messages.msg("git_state_line", lang, branch=branch, commit=commit, tree=tree)
    else:
        git_line = messages.msg("git_state_not_git", lang)

    if files_touched:
        rows = ["| File | State | Note |", "|---|---|---|"]
        for entry in files_touched:
            path = entry.get("path", "")
            state = entry.get("state", "")
            note = entry.get("note", "")
            rows.append(f"| `{path}` | {state} | {note} |")
        files_block = "\n".join(rows)
    else:
        files_block = messages.msg("files_touched_empty", lang)

    ledger_block = render_ledger(ledger or [], lang, unavailable=ledger_unavailable)
    dialogue_block = render_dialogue(dialogue or [], lang)

    # **요약이 덮을 집합을 CLI 가 계산해 못박는다.** 「고르게 쓰라」는 훈계로는 최신성
    # 편향을 못 막는다(외부 리뷰 지적, 2026-08-18): 꼬리가 이미 원문으로 있는데 요약까지
    # 후반으로 기울면 같은 구간이 **이중 가중**되고 전반은 두 번 밀린다. 그래서 꼬리가
    # 실제로 덮는 UID를 여기서 재고, 그 집합을 요약에서 **빼라고** 지시한다.
    # partition은 **두 목록**이다. 꼬리 목록이 비면 전 대장, 요약 목록이 비면 없음,
    # 둘 다 있으면 일부다 — 세 문면은 목록의 성질에서 나오며 새 정책 조건이 없다.
    #
    # **저장본은 개수만 남기지 않는다.** 꼬리에 실린 대장 UID는 대화 행 최대 30개보다
    # 많을 수 없으므로 그 작은 목록을 그대로 기록한다. 저장본 대장과의 차집합으로 exact
    # 요약 대상을 재구성하며, 불연속 꼬리를 구간으로 다시 해석하지 않는다.
    span, carried_uids = recap_partition(ledger or [], dialogue or [])
    carried = len(carried_uids)
    # 분모도 partition과 같은 UID 보유 행을 센다. 원시 ledger 행 수를 쓰면 UID 없는
    # 행이 섞였을 때 문면의 total != covers + carried가 되어 exact 설명이 깨진다.
    total = len(span) + carried
    carried_line = messages.msg(
        "recap_carried_uids", lang,
        uids=json.dumps(carried_uids, ensure_ascii=False))
    # 덮인 것이 하나도 없으면 못 이은 것이다(대장이 비어도 여기) — 그때는 전 구간이 맞다.
    if not carried_uids:
        recap_scope_line = messages.msg("recap_scope_full", lang)
    elif not span:
        recap_scope_line = messages.msg("recap_scope_empty", lang)
    else:
        recap_scope_line = messages.msg("recap_scope_bounded", lang,
                                        total=total, carried=carried, covers=len(span))

    front = (
        "---\n"
        f"topic: {meta['topic']}\n"
        f"created: {meta['created']}\n"
        f"project_root: {meta['project_root']}\n"
        f"status: {meta['status']}\n"
        f"prev: {meta['prev'] if meta['prev'] else 'null'}\n"
        f"source: {meta['source']}\n"
        # lang: 저장 언어. resume 이 지시문을 재개 시점에 만들므로 이게 있어야 저장 언어로
        # 복원된다. 옛 파일엔 없으므로 읽는 쪽은 부재를 허용하고 언어체인으로 폴백한다.
        f"lang: {meta.get('lang') or 'null'}\n"
        # R8: 저작 조건 기록. 「형식이 잘한 건가 모델이 잘한 건가」를 나중에 가르려면
        # 저장본 자체에 조건이 남아야 한다(실측: E1·E2·E3 세 표본이 전부 모델 미확인으로
        # 떠서 채점 해석이 추정에 머물렀다). writer_model 은 어댑터 자기 신고라 비어 있을
        # 수 있고, session_id 는 하네스가 준 값이라 결정적이다 — 그것으로 나중에 조회한다.
        f"writer_model: {meta.get('writer_model') or 'null'}\n"
        f"writer_effort: {meta.get('writer_effort') or 'null'}\n"
        f"writer_session: {meta.get('writer_session') or 'null'}\n"
        # 조직이 이 작업을 부르는 이름(라운드·티켓·에픽). 저장하는 세션이 적고,
        # 재개는 새로 판단하지 않고 이 값을 그대로 실어 나른다. 토픽과 다른 축이다 —
        # 토픽은 파일 이름이고 한 작업이 여러 토픽에 흩어진다.
        f"work_id: {meta.get('work_id') or 'null'}\n"
        # 한 세션에서 두 번 이상 저장할 때, 이 본문이 **어느 시점 이후**를 덮는지.
        # null 이면 세션 처음부터다. 이게 없으면 두 번째 저장본만 읽은 사람이
        # 「세션이 여기서 시작됐다」고 오해한다 — 델타를 전체로 읽는 사고.
        f"covers_from: {meta.get('covers_from') or 'null'}\n"
        # 스키마 강등 표식. **본문 스탬프만으로는 관측 경로가 없다** — writer_model 을 안 남겨
        # 저작 모델이 추정뿐이 됐던 것과 같은 교훈이다. 여기 있어야 인덱스·집계가 읽는다.
        f"schema_demoted: {'true' if meta.get('schema_demoted') else 'false'}\n"
        f"schema_problems: {meta.get('schema_problems') or 'null'}\n"
        # R8 v6: 다음 행동의 근거와 대상은 본문 인용만으로 남기지 않는다. JSON 배열은
        # 기존 단순 frontmatter reader가 문자열로 보존할 수 있어 새 Markdown 파서가 필요 없다.
        f"body_contract: {meta.get('body_contract', 1)}\n"
        f"exact_source_uids: {json.dumps(meta.get('exact_source_uids') or [], ensure_ascii=False)}\n"
        f"exact_target_paths: {json.dumps(meta.get('exact_target_paths') or [], ensure_ascii=False)}\n"
        # 이 토픽에서 마지막으로 매긴 원칙 후보 번호(R17). 닫힌 후보는 다음 판에 안 실리므로
        # 본문만 보고 세면 닫힌 번호를 다시 쓴다.
        f"principle_seq: {meta.get('principle_seq') or 0}\n"
        # 열린 후보를 이어 싣지 못한 저장본(R17). 파일 이름 → 못 읽은 채 번호를 매기기
        # 시작한 자리. 다음 저장이 다시 읽어 되살린다. 없으면 줄도 없다.
        + (f"principle_unread: {json.dumps(meta['principle_unread'], ensure_ascii=False)}\n"
           if meta.get("principle_unread") else "") +
        (f"standing_exclusions: {json.dumps(meta['standing_exclusions'], ensure_ascii=True)}\n"
         if meta.get("standing_exclusions") else "") +
        f"git_branch: {git['branch'] if git['branch'] else 'null'}\n"
        f"git_commit: {git['commit'] if git['commit'] else 'null'}\n"
        f"git_dirty: {('true' if git['dirty'] else 'false') if git['is_git'] else 'null'}\n"
        "---\n"
    )

    summary = meta.get("summary") or meta["topic"]
    body = (
        f"\n# Handoff: {meta['topic']} - {created_human}\n\n"
        f"> {summary}\n\n"
        # `Intent And Purpose` 가 상태 절(Done…)보다 앞이다 — 상태 축만 있으면 최신 것만으로도
        # 문법적으로 다 채워져 세션 전반이 증발한다. 전수 보증은 맨 끝 `Utterance Ledger` 가 진다.
        "## Intent And Purpose\n\n"
        f"{messages.msg('intent_note', lang)}\n\n"
        f"{_section(sections.get('intent'), messages.msg('intent_default', lang))}\n\n"
        "## Done\n\n"
        f"{_section(sections.get('done'), messages.msg('done_default', lang))}\n\n"
        "## Open\n\n"
        f"{_section(sections.get('open'), messages.msg('open_default', lang))}\n\n"
        "## Failed Attempts\n\n"
        f"{_section(sections.get('failed_attempts'), messages.msg('failed_attempts_default', lang))}\n\n"
        "## Not Tried Yet\n\n"
        f"{_section(sections.get('not_tried'), messages.msg('not_tried_default', lang))}\n\n"
        "## Blockers And Questions\n\n"
        f"{_section(sections.get('blockers'), messages.msg('blockers_default', lang))}\n\n"
        "## Git State\n\n"
        f"{git_line}\n\n"
        f"{messages.msg('git_state_note', lang)}\n\n"
        "## Files Touched\n\n"
        f"{files_block}\n\n"
        "## Decisions\n\n"
        f"{messages.msg('decisions_note', lang)}\n\n"
        f"{_section(sections.get('decisions'), messages.msg('decisions_default', lang))}\n\n"
        "## Unapproved Proposals\n\n"
        f"{messages.msg('unapproved_note', lang)}\n\n"
        f"{_section(sections.get('unapproved'), messages.msg('unapproved_default', lang))}\n\n"
        "## Verification\n\n"
        f"{_section(sections.get('verification'), messages.msg('verification_default', lang))}\n\n"
        # 사고는 교훈의 **원료**다. 증류 결과(Lessons)보다 먼저 온다.
        "## Incidents\n\n"
        f"{messages.msg('incidents_note', lang)}\n\n"
        f"{_section(sections.get('incidents'), messages.msg('incidents_default', lang))}\n\n"
        # 경험 축 — 프로젝트를 넘어 재사용되는 것만. 0건이 정상이다.
        "## Lessons\n\n"
        f"{messages.msg('lessons_note', lang)}\n\n"
        f"{_section(sections.get('lessons'), messages.msg('lessons_default', lang))}\n\n"
        # 원칙 후보(R17) — 사용자 확인을 기다리는 것이라 규율(Standing Directives)과 다른 절이다.
        "## Principle Candidates\n\n"
        f"{messages.msg('principle_note', lang)}\n\n"
        f"{_section(sections.get('principles'), messages.msg('principle_unjudged', lang))}\n\n"
        # 대장은 **데이터**다(Git State·Files Touched 와 같은 급). 어댑터가 배열로 넘기고
        # CLI 가 렌더한다 — 마크다운을 넘겨받아 정규식으로 파싱하면 형식 사고가 되풀이된다.
        # 가운데쯤 두는 이유: U자 기억 곡선의 회수율 최저 구간에는 색인으로 다시 찾을 수
        # 있는 것을 둔다 — 대장은 UID 로 찾아 읽는 색인이지 흐름으로 읽는 절이 아니다.
        "## Utterance Ledger\n\n"
        f"{ledger_block}\n\n"
        # ── 맥락 전달 묶음 ── 여기서부터 문서 끝까지가 「다음 세션이 마지막에 읽는 것」이다.
        # 목표 1줄은 CLI 가 summary 를 재삽입한다 — 새 입력 없음.
        "## Session Recap\n\n"
        f"{messages.msg('recap_goal_line', lang, summary=summary)}\n\n"
        f"{messages.msg('session_recap_note', lang)}\n"
        f"{carried_line}\n"
        f"{recap_scope_line}\n"
        f"{_section(sections.get('session_recap'), messages.msg('session_recap_default', lang))}\n\n"
        "## Standing Directives\n\n"
        f"{messages.msg('standing_note', lang)}\n\n"
        f"{_section(sections.get('standing'), messages.msg('standing_default', lang))}\n\n"
        "## Exact Next Step\n\n"
        f"{_section(sections.get('exact_next_step'), messages.msg('exact_next_step_default', lang))}\n\n"
        # 원문 꼬리가 문서의 **마지막**이다 — 다음 세션이 읽고 나서 마지막에 남는 것이
        # 직전 대화의 육성이 되게. 자동압축이 자연스러운 이유를 같은 자리에 재현한다.
        "## Recent Dialogue\n\n"
        f"{messages.msg('dialogue_note', lang)}\n\n"
        f"{dialogue_block}\n"
    )
    return front + body


def write_detail(tdir: Path, filename: str, body: str) -> Path:
    """신규 본문은 절대 기존 파일을 덮어쓰지 않는다."""
    tdir.mkdir(parents=True, exist_ok=True)
    path = tdir / filename
    if path.exists():
        raise FileExistsError(f"본문 파일이 이미 존재: {path}")
    atomicio.atomic_write_text(str(path), body)
    return path


def write_latest(tdir: Path, target_filename: str, summary: str) -> None:
    content = (
        f"# LATEST -> {target_filename}\n\n"
        f"[{target_filename}]({target_filename})\n\n"
        f"> {summary}\n"
    )
    atomicio.atomic_write_text(str(tdir / "LATEST.md"), content)


def detect_orphan(tdir: Path, latest_target: str | None, lang: str = "ko") -> str | None:
    """LATEST 가 가리키는 것보다 새 본문파일이 있으면 경고 문자열 (orphan, test 11)."""
    bodies = sorted(
        p.name for p in tdir.glob("*.md") if _BODY_FILE_RE.match(p.name)
    )
    if not bodies:
        return None
    newest = bodies[-1]
    if latest_target is None:
        return messages.msg("orphan_no_pointer", lang, newest=newest)
    if newest > latest_target:
        return messages.msg("orphan_stale_pointer", lang, latest_target=latest_target, newest=newest)
    return None


def _extract_section(body: str, heading: str, skip_quotes: bool = False) -> str:
    """`## <heading>` 섹션의 첫 의미 있는 줄을 한 줄로 돌려준다(마커·체크박스 제거).

    없거나 괄호형 placeholder(`(...)`)뿐이면 빈 문자열. CURRENT.md 집계 보조줄용
    (다음 행동·블로커 추출). 인덱스 역할 유지를 위해 한 줄만 뽑는다.

    `skip_quotes` 는 **CLI 가 인용을 만들어 넣는 절에만** 켠다. 지금은
    `Exact Next Step` 하나다 — 근거 발화 원문과 미승인 경고가 거기 `> ` 로 붙는다.
    근거 원문 앞의 출처 경계 줄(`QUOTE_MARK`, R14-H1 S6)도 CLI 가 넣은 것이라 같이 건너뛴다.
    다른 절의 인용은 사용자가 쓴 산문이므로 버리면 안 된다: 전 절에 켰더니
    `> CI 용량이 소진되어 배포가 막혔다` 같은 정당한 블로커가 인덱스에서 사라졌다
    (외부 리뷰 실측).
    """
    in_section = False
    for line in body.splitlines():
        stripped = line.strip()
        if stripped.startswith("## "):
            in_section = stripped[3:].strip() == heading
            continue
        if in_section and stripped:
            # **CLI 가 넣은 인용은 내용이 아니다** — 근거 발화 원문·미승인 경고가
            # `> ` 로 시작한다. 예전에는 `lstrip("-*> ")` 이 인용부호를 벗겨 그것들을
            # 본문처럼 뽑았고, Exact 절 맨 앞에 미승인 경고가 붙자 **인덱스의 「다음:」이
            # 실제 행동 대신 경고문을 싣게 됐다**(외부 리뷰 실측 · test_14 3건).
            if skip_quotes and (stripped.startswith(">") or quote_mark_uid(stripped)):
                continue
            text = stripped.lstrip("-*> ").strip()
            text = re.sub(r"^\[[ xX]\]\s*", "", text)  # checkbox 마커 제거
            if not text:
                continue
            if text.startswith("(") and text.endswith(")"):
                return ""  # 괄호형 placeholder = 내용 없음
            return text
    return ""


def extract_section_block(body: str, heading: str) -> str:
    """`## <heading>` 섹션의 본문 전체를 돌려준다(다음 `## ` 헤딩 직전까지).

    `_extract_section` 은 한 줄만 뽑는 CURRENT.md 보조용이고, 이쪽은 변곡점 색인처럼
    절 전체가 필요한 소비자용이다. 없으면 빈 문자열.
    """
    lines: list[str] = []
    in_section = False
    for line in body.splitlines():
        if line.strip().startswith("## "):
            if in_section:
                break
            in_section = line.strip()[3:].strip() == heading
            continue
        if in_section:
            lines.append(line)
    return "\n".join(lines).strip()


#: 관계 토큰 — **닫힌 집합**. 3군으로 갈리고, 가르는 축은 「이전 것이 아직 살아 있나」다.
#: 목록을 키워서 갚지 않기 위해 예외는 `RELATES` 하나뿐이고, 같은 패턴이 3회 쌓이면
#: 토큰 후보로 올린다(감시 대장의 「회차를 세고 문턱에서 형태를 바꾼다」를 어휘에 적용).
RELATION_TOKENS = (
    # Ⓐ 이전 것이 죽는다
    "REVERSES", "SUPERSEDES", "ABANDONS",
    # Ⓑ 이전 것이 살아 있다
    "NARROWS", "DEFERS", "TRANSFERS", "CONFIRMS",
    # Ⓒ 이전 것이 안 끝났다
    "RETRIES", "CONTINUES", "SPLITS", "RESOLVES",
    # 예외 — 닫힌 집합에 안 맞을 때만. 산문 한 줄을 함께 적는다.
    "RELATES",
)

#: 이 토큰이 가리키면 대상 결정은 **무효**가 된다. 부정 색인이 이걸로 죽은 결정을 모은다.
#:
#: `RETRIES` 가 여기 있는 이유: 재시도당한 것은 **그 방법이 실패했다는 뜻**이므로 더 이상
#: 유효하지 않다. `SUPERSEDES` 와 죽는 결과는 같고 사유만 다르다(실패 vs 더 나은 길).
#: 이걸 빼두면 부정 색인이 실패한 시도를 못 잡아 「이거 해봤나?」에 답하지 못한다.
RELATION_KILLS = ("REVERSES", "SUPERSEDES", "ABANDONS", "RETRIES")

#: `**madi-r48f-D1**` 또는 `madi-r48f-D1` 로 시작하는 항목. `-L<n>` 은 교훈 ID.
# `\w` 는 Python 3 에서 유니코드다 — 한글 토픽(`topics.normalize_topic` 이 허용한다)이
# ASCII 문자군에 안 걸려 **관계가 조용히 사라지던** 자리다.
_DECISION_ID_RE = re.compile(
    r"^(?:#{1,6}\s+|[-*]?\s*)\*{0,2}([\w]+-[\w.\-]+-[DLSI]\d+)\*{0,2}")
_RELATION_RE = re.compile(
    r"\b(" + "|".join(RELATION_TOKENS) + r")\s*[:：]\s*([^\s,)\]]+)")


#: 들여쓰지 않은 목록 표시나 헤딩으로 시작하는 줄. 목록 꼴 항목은 여기서 끝난다.
_ITEM_START_RE = re.compile(r"(?:[-*+]|\d+[.)]|#{1,6})(?:\s|$)")


def _split_records(section_text: str, head_re: re.Pattern) -> list[tuple[str, str]]:
    """절을 `(머리줄, 항목 전문)` 으로 쪼갠다. 머리줄을 읽는 두 파서가 함께 쓴다.

    항목은 다음 머리줄에서 끝난다. ID 가 없는 항목도 경계다 — 목록 꼴 항목은
    `_ITEM_START_RE` 줄에서, 헤딩 꼴 항목은 본문에 목록을 가지므로(사고의 다섯 칸) 같은
    단계 헤딩에서만 끝난다. 전문은 끝의 빈 줄만 뺀 원문이다.

    승계(`cli._split_rendered_items`)의 경계 `- **` 와 다르다. 승계는 CLI 가 렌더한 절을
    옮기지만, 이쪽은 ID 없는 항목이 섞인 손으로 쓴 옛 절도 읽어 한 항목만 보여 준다.
    """
    records: list[tuple[str, list[str]]] = []
    lines, heading = None, ""
    for raw in section_text.splitlines():
        if head_re.match(raw):
            lines = [raw]
            records.append((raw, lines))
            heading = raw.split(None, 1)[0] + " " if raw.startswith("#") else ""
        elif lines is not None and (raw.startswith(heading) if heading
                                    else _ITEM_START_RE.match(raw)):
            lines = None
        elif lines is not None:
            lines.append(raw)
    return [(head, "\n".join(body).rstrip()) for head, body in records]


def parse_decisions(section_text: str) -> list[dict]:
    """`## Decisions` / `## Unapproved Proposals` 의 **머리줄 레코드만** 뽑는다.

    반환: `{"id", "text", "full_text", "owner", "relations": [{"token", "target"}]}`.
    `full_text` 는 사람이 읽을 항목 원문이고, 구조로 해석하지 않는다.

    ID 가 없는 항목은 **건너뛴다.** 없는 ID 를 지어내면 색인이 거짓이 된다 — 옛 저장본은
    ID 가 없으므로 자연히 색인에 안 오르고, 그건 「소급 재작성 금지」의 결과다.

    **판단을 넣지 않는다.** 관계 토큰은 닫힌 집합과 문자 일치로만 잡고, 그 관계가 타당한지는
    보지 않는다.
    """
    items: list[dict] = []
    for raw, full_text in _split_records(section_text, _DECISION_ID_RE):
        head = _DECISION_ID_RE.match(raw)
        rest = raw[head.end():].strip(" *:—-")
        item = {"id": head.group(1), "text": rest, "full_text": full_text,
                "owner": "", "relations": []}

        # 전에는 ID 뒤의 모든 줄을 같은 항목의 구조로 재해석했다. 그래서 CLI 가 넣은
        # 인용 원문과 어댑터 해석 산문 속 관계 토큰까지 관계·주체가 됐다. 이제 관계와
        # 주체는 render_decisions 계약대로 **머리줄에서만** 읽고, 그 아래 줄은 본문으로 둔다.
        for match in _RELATION_RE.finditer(raw):
            token, target = match.group(1), match.group(2)
            # `RELATES` 는 **산문 이유가 본체**다 — 그게 3회 쌓여 토큰 승격 후보가 된다.
            # 토큰과 대상만 뽑고 이유를 버리면 승격 심사할 재료가 안 남아 장치가 못 돈다.
            note = ""
            if token == "RELATES":
                tail = raw[match.end():]
                cut = min((tail.index(c) for c in ")]" if c in tail), default=len(tail))
                note = tail[:cut].strip(" ,—-:")
            rel = {"token": token, "target": target, "note": note}
            if rel not in item["relations"]:
                item["relations"].append(rel)
        if "누가:" in raw:
            # `chair(미승인)` 의 닫는 괄호를 자르면 안 된다 — 승인 여부가 그 안에 있다.
            item["owner"] = raw.split("누가:", 1)[1].strip(" *")
        items.append(item)
    return items


_INCIDENT_HEADING_RE = re.compile(
    r"^###(?!#)\s+\*{0,2}([\w]+-[\w.\-]+-I\d+)\*{0,2}(?=\s|$)")


def parse_incident_records(section_text: str) -> list[dict]:
    """유효한 ``### <ID>`` 사고 헤딩에서만 ID·관계 레코드를 만든다.

    사고의 다섯 칸은 보존해야 할 산문이다. 그 본문을 ``parse_decisions`` 로 훑으면 목록형
    ID나 ``RETRIES:`` 설명이 과거 ID 사전과 파생 색인에 섞인다. 이 함수가 사고 관계의
    유일한 구조 경계다: 정확한 3단계 헤딩, 완전형 ``-I<n>`` ID, 헤딩 한 줄의 관계만 읽는다.

    ``_unknown_relation_tokens`` 는 저장 게이트가 같은 레코드에서 닫힌 집합을 검사하도록
    함께 생산하는 내부 값이다. 공개 결정 색인은 이 내부 값은 내보내지 않는다.
    """
    records: list[dict] = []
    for heading, full_text in _split_records(section_text, _INCIDENT_HEADING_RE):
        parsed = parse_decisions(heading)
        if not parsed:
            continue
        item = parsed[0]
        item["full_text"] = full_text
        unknown: list[str] = []
        for group in re.findall(r"\(([^)]*)\)", heading):
            for token in re.findall(
                    r"(?:^|,)\s*([A-Za-z]+)\s*[:：]\s*[^\s,\)]+", group):
                if token not in RELATION_TOKENS:
                    unknown.append(token)
        item["_unknown_relation_tokens"] = unknown
        records.append(item)
    return records


def is_full_decision_id(value: str) -> bool:
    """`<프로젝트>-<토픽>-D<n>` 완전형인가."""
    return bool(_DECISION_ID_RE.match(value.strip()))


# 머리 형태 둘을 다 읽는다: 목록(`- **D1**`)과 헤딩(`### I1 — 제목`).
# 교훈·사고가 헤딩 형식을 쓰는데 목록만 읽던 탓에 **축약 ID 가 정규화되지 않고
# 색인·관계 토큰에서 통째로 빠졌다**(사고 대장 도입 때 실측).
_SHORT_ID_RE = re.compile(r"(?m)^(\s*(?:#{1,6}\s+|[-*]?\s*))\*{0,2}([DLSI]\d+)\*{0,2}(?=\s|$)")


def normalize_decision_ids_in_block(block: str, project: str, topic: str) -> str:
    """절 본문의 축약 ID(`**D1**`)를 완전형으로 바꾼다. 이미 완전형이면 그대로.

    어댑터가 같은 문서 안에서 `D1` 로 줄여 써도 되게 한 대신, **저장 시 CLI 가 정규화**한다.
    안 하면 색인이 `D1` 을 여러 토픽에서 같은 것으로 보게 된다.
    """
    if not block:
        return block

    def sub(match):
        return f"{match.group(1)}**{decision_id_prefix(project, topic)}-{match.group(2)}**"

    block = _SHORT_ID_RE.sub(sub, block)

    # 어댑터는 이전 판본을 보고 **옛 접두 완전형**을 그대로 옮겨 적는다. 축약만
    # 정규화하면 그 경로가 통째로 빠진다 — 관계 토큰의 target 도 같이 새는 자리다.
    aliases = decision_id_prefix_aliases(project, topic)
    for legacy in aliases[1:]:
        block = _legacy_id_re(legacy).sub(
            lambda m: f"{aliases[0]}-{m.group(1)}", block)
    return block


def decision_id_prefix(project: str, topic: str) -> str:
    """ID 앞머리. **토픽이 이미 프로젝트명으로 시작하면 겹쳐 쓰지 않는다.**

    실측: 프로젝트 `madi` + 토픽 `madi-operational-floor` → `madi-madi-operational-floor-D1`.
    기능엔 지장이 없으나 읽기 나쁘고, ID 는 사람이 인용하는 값이라 짧을수록 낫다.
    """
    if topic == project or topic.startswith(f"{project}-"):
        return topic
    return f"{project}-{topic}"


def decision_id_prefix_aliases(project: str, topic: str) -> tuple[str, ...]:
    """이 토픽을 가리켜 온 접두 전부. **첫 값이 정규형이다.**

    v0.4.0 이전에는 접두가 언제나 `{project}-{topic}` 이었다. 토픽이 프로젝트명으로
    시작하면 `madi-madi-operational-floor-D1` 처럼 겹쳐 읽혀서 그 규칙을 바꿨는데,
    **이미 저장된 판본에는 옛 접두가 그대로 남는다.**

    두 접두를 서로 다른 결정으로 보면 재개가 같은 결정을 두 벌 싣는다 — 실측으로
    madi 재개가 44건을 실었고 고유한 것은 25건이었다(`D1`~`D19` 가 전부 두 벌).

    그래서 판독기에 「두 이름을 같게 보라」를 넣지 않는다. 그건 조항을 하나 더 얹는
    것이고, 판독 쪽 두 함수는 이미 P-C 중단 신호가 난 자리다. 대신 **저장 입구에서
    한 형식으로 접는다.** 정본이 하나면 읽는 쪽은 아무것도 몰라도 된다.
    """
    canonical = decision_id_prefix(project, topic)
    legacy = f"{project}-{topic}"
    return (canonical,) if legacy == canonical else (canonical, legacy)


#: ID 를 이루는 글자. 앞뒤에 이게 붙어 있으면 **더 긴 ID 의 일부**이지 이 ID 가 아니다.
#: `\w` 는 Python 3 에서 유니코드다 — 한글 토픽이 여기 걸린다(이 코드베이스는 허용한다).
_ID_CHAR = r"[\w.-]"


def _legacy_id_re(prefix: str) -> "re.Pattern[str]":
    """옛 접두가 붙은 완전형 ID 를 잡는 정규식. 번호는 그룹 1 로 돌려준다.

    `\\b` 로는 못 막는다 — `-` 와 `.` 이 단어 경계라 **다른 프로젝트 ID 안에서 매치가
    시작한다.** 실측(외부 리뷰): 이 토픽이 `demo`/`demo-work` 일 때 남의 관계 대상
    `other-demo-demo-work-D7` 이 `other-demo-work-D7` 로 바뀌어, 관계가 조용히 엉뚱한
    결정을 가리켰다.

    그래서 경계를 「단어」가 아니라 **「ID 를 이루는 글자」**로 잡는다. 앞뒤에 ID 글자가
    붙어 있으면 더 긴 ID 의 일부이므로 건드리지 않는다.
    """
    return re.compile(
        r"(?<!" + _ID_CHAR + r")" + re.escape(prefix)
        + r"-([DLSI]\d+)(?!" + _ID_CHAR + r")")


def fold_legacy_decision_id(value: str, project: str, topic: str) -> str:
    """완전형 ID 의 접두가 옛 별칭이면 정규형으로 바꾼다. 아니면 그대로."""
    aliases = decision_id_prefix_aliases(project, topic)
    for legacy in aliases[1:]:
        if value.startswith(f"{legacy}-"):
            return f"{aliases[0]}-{value[len(legacy) + 1:]}"
    return value


def normalize_decision_id(raw: str, project: str, topic: str) -> str:
    """`D1` 같은 축약을 완전형으로. 완전형이면 접두만 정규형으로 접는다."""
    value = raw.strip().strip("*")
    if _DECISION_ID_RE.match(value):
        return fold_legacy_decision_id(value, project, topic)
    if re.fullmatch(r"[DLSI]\d+", value):
        return f"{decision_id_prefix(project, topic)}-{value}"
    return value


def iter_topic_dirs(root: str, include_archived: bool = False):
    """(tdir, topic, archived) 를 토픽명 순으로 낸다. 읽기 전용."""
    base = Path(root) / ".handoff"
    if not base.is_dir():
        return
    scopes = [(base, False)]
    if include_archived and (base / "archived").is_dir():
        scopes.append((base / "archived", True))
    for scope, archived in scopes:
        for tdir in sorted(p for p in scope.iterdir() if p.is_dir()):
            if not archived and tdir.name == "archived":
                continue
            yield tdir, tdir.name, archived


def iter_body_files(root: str, include_archived: bool = False):
    """(topic, archived, path) 를 토픽명·파일명 순으로 낸다. 읽기 전용.

    **체인에 없는 고아 본문도 낸다** — 동시 저장에서 진 저장본이 여기 섞인다. 결정 색인은
    그래서 이걸 쓰지 않고 `_chain_bodies` 를 쓴다(같은 ID 오염 방지).
    """
    for tdir, topic, archived in iter_topic_dirs(root, include_archived):
        for path in sorted(p for p in tdir.glob("*.md") if _BODY_FILE_RE.match(p.name)):
            yield topic, archived, path


class TopicSummary:
    """INDEX/CURRENT 집계용 토픽 1건."""

    def __init__(self, topic: str, group: str, summary: str, date: str,
                 latest_target: str | None, archived: bool, warning: str | None,
                 next_step: str = "", blocker: str = ""):
        self.topic = topic
        self.group = group  # active|waiting|watching|done
        self.summary = summary
        self.date = date
        self.latest_target = latest_target
        self.archived = archived
        self.warning = warning
        self.next_step = next_step  # CURRENT.md 보조줄 (## Exact Next Step)
        self.blocker = blocker      # CURRENT.md 보조줄 (## Blockers And Questions)


def _read_topic_summary(root: str, tdir: Path, archived: bool, lang: str = "ko") -> TopicSummary | None:
    if not tdir.is_dir():
        return None
    # `.handoff/` 아래에는 토픽 외에도 round evidence·brief·artifact bundle 디렉터리가
    # 함께 존재할 수 있다. 토픽의 정식 진입점은 LATEST.md 이므로, 그것이 없는 디렉터리를
    # status=active·요약 없음인 가짜 토픽으로 INDEX/CURRENT에 올리지 않는다.
    if not (tdir / "LATEST.md").is_file():
        return None
    target = read_latest_target(tdir)
    detail_text = ""
    raw_status = None
    summary = ""
    date = ""
    next_step = ""
    blocker = ""
    if target and (tdir / target).exists():
        # 손상된 본문 하나가 목록·색인 전체를 죽이면 안 된다 — 읽기 실패는
        # 「내용 없음」으로 낮춰 읽고, 그 사실은 저장 게이트가 따로 소리 낸다.
        try:
            detail_text = (tdir / target).read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            detail_text = ""
        front, body = parse_frontmatter(detail_text)
        raw_status = front.get("status")
        summary = front.get("summary", "")
        created = front.get("created", "")
        date = created[:16].replace("T", " ") if created else ""
        if not summary:
            for line in body.splitlines():
                if line.strip().startswith(">"):
                    summary = line.strip().lstrip("> ").strip()
                    break
        next_step = _extract_section(body, "Exact Next Step", skip_quotes=True)
        blocker = _extract_section(body, "Blockers And Questions")
        # 언어중립 기본값 판정: ko/en 어느 언어로 저장된 본문이든
        # "블로커 없음" 계열 placeholder 는 상수집합(messages.BLOCKER_DEFAULTS) 비교로
        # 빈 값 처리한다 — ko 문자열 substring 의존을 제거.
        if blocker in messages.BLOCKER_DEFAULTS:
            blocker = ""
        if not date and target:
            date = target[:10]
    elif target:
        date = target[:10]

    # 라이브 INDEX 호환: frontmatter status 부재 시 포인터/요약 텍스트의 종료신호
    # (CLOSED/closed/done) 를 fallback 으로 읽는다.
    if raw_status is None:
        latest_text = ""
        latest_file = tdir / "LATEST.md"
        if latest_file.exists():
            try:
                latest_text = latest_file.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                latest_text = ""
        haystack = f"{latest_text}\n{summary}"
        if re.search(r"\b(CLOSED|closed|done)\b", haystack):
            raw_status = "done"

    group, warning = status_mod.normalize_status(raw_status, lang)
    return TopicSummary(tdir.name, group, summary or messages.msg("index_no_summary", lang),
                        date or "", target, archived, warning,
                        next_step=next_step, blocker=blocker)


def scan_topics(root: str, include_archived: bool = False, lang: str = "ko") -> list[TopicSummary]:
    """active(+선택적 archived) 토픽 요약을 LATEST 스캔으로 수집."""
    base = handoff_root(root)
    out: list[TopicSummary] = []
    if base.is_dir():
        for child in sorted(base.iterdir()):
            if not child.is_dir() or child.name == "archived" or child.name.startswith("."):
                continue
            summary = _read_topic_summary(root, child, archived=False, lang=lang)
            if summary:
                out.append(summary)
    if include_archived:
        arch = base / "archived"
        if arch.is_dir():
            for child in sorted(arch.iterdir()):
                if not child.is_dir():
                    continue
                summary = _read_topic_summary(root, child, archived=True, lang=lang)
                if summary:
                    out.append(summary)
    return out


def regenerate_index(root: str, lang: str = "ko") -> None:
    """INDEX.md 를 LATEST 스캔으로 재생성 (active + archived). 자동 archive 이동 없음."""
    topics = scan_topics(root, include_archived=True, lang=lang)
    lines = [messages.msg("index_title", lang), "", "| Topic | Status | Date | Summary |", "|---|---|---|---|"]
    for summary in topics:
        status_label = summary.group
        if not summary.archived and summary.group == "done":
            status_label = messages.msg("index_status_archive_suggested", lang)
        elif summary.archived:
            status_label = messages.msg("index_status_archived", lang, group=summary.group)
        lines.append(
            f"| {summary.topic} | {status_label} | {summary.date} | {summary.summary} |"
        )
    text = "\n".join(lines) + "\n"
    atomicio.atomic_write_text(str(handoff_root(root) / "INDEX.md"), text)
