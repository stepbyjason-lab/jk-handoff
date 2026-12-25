"""명령 디스패치 — 어댑터가 호출하는 공용 진입점.

모든 파일쓰기는 여기(및 하위 모듈)에서만 일어난다. 어댑터는 구조화 입력(dict/JSON)을
넘기고 결과 dict 를 받아 사용자에게 보고만 한다.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from . import atomicio, current, detail, messages, principles, repo, status as status_mod, topics
from . import transcript as transcript_mod

__all__ = ["cmd_save", "cmd_list", "cmd_find", "cmd_resume", "cmd_archive", "cmd_reindex",
           "cmd_decisions", "cmd_negative", "cmd_utterances"]


_VALID_SOURCES = ("claude-code", "codex", "antigravity")

# 재개 화면(「4. 현재 관측」)에 실을 변경 경로 상한. 전체 목록은 JSON `live_changed_paths` 가 가진다.
_RESUME_PATH_SHOW_LIMIT = 5

# 어댑터가 채우는 절 **11개**. `Git State`·`Files Touched`·`Utterance Ledger` 는 CLI 가
# 만드는 데이터 블록이라 여기 없다 — 그 셋을 합쳐 본문 헤딩은 14개다.
_CANONICAL_SECTION_KEYS = (
    "intent",
    "done", "open", "failed_attempts", "not_tried",
    "blockers", "decisions", "unapproved", "exact_next_step", "verification",
    "lessons", "standing", "session_recap", "incidents",
)

# 절 키 ↔ 본문 헤딩. 처분 대장의 `담긴 곳` 이 헤딩 이름으로 오므로 되돌릴 표가 필요하다.
# `detail.LEDGER_DESTINATIONS` 는 이 표의 **부분집합**이다(테스트가 검사한다) —
# `Session Recap` 만 목적지가 아니다: 대장 **전체의** 요약이라, 발화 하나를 「요약에
# 담았다」로 처분하는 것은 순환이고 회피다.
_SECTION_HEADINGS = {
    "intent": "Intent And Purpose",
    "done": "Done",
    "open": "Open",
    "failed_attempts": "Failed Attempts",
    "not_tried": "Not Tried Yet",
    "blockers": "Blockers And Questions",
    "decisions": "Decisions",
    "unapproved": "Unapproved Proposals",
    "exact_next_step": "Exact Next Step",
    "verification": "Verification",
    "incidents": "Incidents",
    "lessons": "Lessons",
    "standing": "Standing Directives",
    "session_recap": "Session Recap",
}

# alias 테이블은 "정규화 규칙을 거쳐도 canonical 과 형태가 다른 것"만 담는다.
# 대소문자·공백·하이픈 변형은 정규화 규칙 자체가 이미 처리하므로 alias 로 중복 등재하지 않는다
# (예: "Done"/"DONE"/"failed attempts"/"Failed Attempts" 는 alias 테이블에 넣지 않는다 —
#  아래 정규화만으로 이미 canonical 과 일치한다).
_SECTION_KEY_ALIASES = {
    "not_tried_yet": "not_tried",
    "blockers_and_questions": "blockers",
    "unapproved_proposals": "unapproved",
    "intent_and_purpose": "intent",
}


def _default_global_root(source: str = "claude-code") -> str:
    """Writer-local global index root.

    The project `.handoff/` tree remains the shared source of truth. The thin
    CURRENT.md index defaults to the writer's own app directory so Codex saves
    are not blocked or made noisy by a dirty/ahead Claude config repo.
    """
    if source == "codex":
        return os.path.expanduser("~/.codex")
    if source == "antigravity":
        return os.path.expanduser("~/.gemini/antigravity")
    return os.path.expanduser("~/.claude")


def _validate_source(raw: str | None, warnings: list[str], lang: str) -> str:
    """source 를 화이트리스트로 게이트한다 (frontmatter 주입 방어).

    개행/미인식 값은 거부하고 claude-code 로 강등 + 경고.
    """
    value = (raw or "claude-code").strip()
    if value not in _VALID_SOURCES:
        warnings.append(
            messages.msg("warn_unknown_source", lang, value=value,
                        allowed=", ".join(_VALID_SOURCES))
        )
        return "claude-code"
    return value


def _normalize_section_key(raw_key: str) -> str | None:
    """strip → lowercase → 영숫자 외 문자는 전부 `_` 로 치환 → 연속/양끝 `_` 제거.

    "Blockers & Questions" -> "blockers_questions" (alias 미매치 → 미인식 키로 경고,
    크래시는 없음 — 특수문자 포함 입력에 대한 방어적 동작이지 신규 alias 요구사항 아님).
    "Not Tried Yet?" -> "not_tried_yet" (트레일링 특수문자에도 안전).
    """
    normalized = re.sub(r"[^a-z0-9]+", "_", raw_key.strip().lower()).strip("_")
    if normalized in _CANONICAL_SECTION_KEYS:
        return normalized
    return _SECTION_KEY_ALIASES.get(normalized)


def _normalize_sections(raw_sections: object, warnings: list[str], lang: str) -> dict:
    """반환값은 canonical 키만 key 로 갖는 *부분* dict 다 — 매핑 안 된 canonical 은
    key 자체가 없다(전체 9-key dict 로 미리 채우지 않는다). assemble_body() 의 기존
    `sections.get('done')` 류 `.get()` 호출이 그대로 기본값 fallback 을 처리하므로
    이 반환 계약과 100% 호환된다. assemble_body() 시그니처·로직은 수정하지 않는다.
    """
    if not isinstance(raw_sections, dict):
        if raw_sections:  # None/빈 값이 아닌데 dict 도 아니면 입력 오류
            warnings.append(messages.msg("warn_invalid_sections", lang))
        return {}

    # canonical 별로 (원본 키, 값) 을 raw_sections 순회 순서(=payload insertion order)대로 버킷팅.
    buckets: dict[str, list[tuple[str, object]]] = {}
    for raw_key, value in raw_sections.items():
        if not isinstance(raw_key, str):
            warnings.append(messages.msg("warn_unknown_section_key", lang, section_key=repr(raw_key)))
            continue
        canonical = _normalize_section_key(raw_key)
        if canonical is None:
            warnings.append(messages.msg("warn_unknown_section_key", lang, section_key=raw_key))
            continue
        buckets.setdefault(canonical, []).append((raw_key, value))

    result: dict[str, object] = {}
    for canonical, entries in buckets.items():
        if len(entries) == 1:
            kept_key, kept_value = entries[0]
        else:
            # 충돌 해소(2개든 3개 이상이든 동일 규칙): (1) 원본 키가 canonical 문자열과
            # 정확히 같은 항목이 있으면 값 유무와 무관하게 그 값을 채택(빈 문자열이어도
            # 채택 — 인지된 트레이드오프) (2) 없으면 buckets 진입 순서(=raw_sections 순회 중
            # 그 canonical 에 처음 도달한 원본 키) 채택 (3) 나머지는 전부 ignored_keys.
            exact = [e for e in entries if e[0] == canonical]
            kept_key, kept_value = exact[0] if exact else entries[0]
            ignored_keys = [k for k, _ in entries if k != kept_key]
            warnings.append(messages.msg(
                "warn_duplicate_section_key", lang,
                canonical=canonical, kept=kept_key, ignored=", ".join(ignored_keys),
            ))
        # value 자체가 문자열이 아니면(외부 payload 가 int/list/dict 등을 보낸 경우)
        # assemble_body()._section() 의 `(value or "").strip()` 에서 크래시하므로,
        # 여기서 버킷에 넣지 않고 경고만 남긴다(강제 str() 형변환은 하지 않는다 —
        # 계약 지시: dict/list 를 문자열화하면 쓰레기가 본문에 그대로 남는다).
        if not isinstance(kept_value, str):
            warnings.append(messages.msg(
                "warn_invalid_section_value", lang,
                canonical=canonical, section_key=kept_key,
            ))
            continue
        result[canonical] = kept_value
    return result


def _cross_project_files(root: str, files_touched: object) -> list[str]:
    """files_touched 중 프로젝트 루트 밖 경로를 찾아 정규화된 문자열 목록으로 반환한다.

    결정적 판정: `~` 전개 → 상대경로는 root 기준 결합 → `.resolve()`(심볼릭 해소) →
    `Path.is_relative_to(root.resolve())` 로 containment 판정(문자열 prefix 금지 —
    형제 `<root>-old` 오판 방지). path 가 str 이 아니거나 결측/빈문자면 skip.

    resolve() 실패(널바이트·overlong·심볼릭 루프 등)는 예외 종류(OSError·ValueError·
    RuntimeError)를 불문하고 **원본 경로를 그대로 플래그**한다 — 위치 판정 불가는 '루트
    안=안전'이 아니라 '의심'이므로 조용히 흘리지 않는다(fail toward warning). 이로써
    지원 Python 범위(3.10+)에서 resolve 예외로 save 가 크래시하는 경로도 함께 봉쇄된다.

    재개 컨텍스트 오염 방어의 보조 결정적 게이트다 — narrative(자유서술) 오염은 CLI 가
    판정 불가라 어댑터 규칙이 정본이고, 이 함수는 결정적으로 판정 가능한 경로 표면만 맡는다.
    """
    if not isinstance(files_touched, list):
        return []
    root_resolved = Path(root).resolve()
    out: list[str] = []
    for entry in files_touched:
        if not isinstance(entry, dict):
            continue
        path = entry.get("path")
        if not isinstance(path, str) or not path.strip():
            continue
        expanded = os.path.expanduser(path)
        candidate = Path(expanded)
        if not candidate.is_absolute():
            candidate = Path(root) / candidate
        try:
            resolved = candidate.resolve()
        except (OSError, ValueError, RuntimeError):
            # 판정 불가 → 안전으로 흘리지 않고 원본 경로를 플래그(크래시도 방지).
            out.append(path)
            continue
        if not resolved.is_relative_to(root_resolved):
            out.append(str(resolved))
    return out


def _resume_prompt(project_name: str, root: str, topic: str, summary: str, lang: str) -> str:
    """새 세션에 그대로 붙여넣어 이어가는 프롬프트. 결정적(같은 입력→바이트 동일).

    **짧게 유지한다.** 긴 재개 지시는 여기 싣지 않고 `resume_directives()` 가 재개 시점에
    직접 낸다 — 저장 세션이 긴 report 를 중계하다 빠뜨리는 사고가 반복됐고(사용자 실측),
    모델에게 긴 원문 중계를 시키는 구조 자체가 취약하기 때문이다. 부수 효과로 지시문이
    저장 시점에 동결되지 않아 옛 저장본을 재개해도 항상 최신 지시가 나간다.

    마지막 줄의 **위임 문장이 필수 부품**이다. 도구 출력은 「관찰된 데이터」라 사용자 발화보다
    권위가 낮은데, 이 문장이 그것을 사용자 지시로 격상시킨다(3벤더 실측으로 확인).

    프로젝트명 우선 + 절대경로는 힌트(크로스머신). summary 는 공백·개행을 1줄로 접고,
    사용자 미입력(=topic 폴백)이면 요약 줄을 생략한다.
    """
    # 공백·개행 1줄화 + 코드펜스(```) 무력화 — report 의 ```text 블록이 깨지지 않게.
    summary_line = " ".join(summary.split()).replace("```", "'''")
    lines = [
        messages.msg("resume_intro1", lang),
        "",
        messages.msg("resume_project_line", lang, project_name=project_name, root=root),
        messages.msg("resume_topic_line", lang, topic=topic),
    ]
    if summary_line and summary_line != topic:
        lines.append(messages.msg("resume_summary_line", lang, summary_line=summary_line))
    lines += [
        "",
        messages.msg("resume_pointer", lang, topic=topic),
    ]
    return "\n".join(lines)


def _defuse_block_markers(value: str) -> str:
    """적재된 원문 안의 **줄머리** 블록 표식을 한 칸 들여쓴다. 글자는 지우지 않는다.

    블록 표식(`━━━ N. … ━━━`)은 무엇으로 바꾸든, **그것을 논한 대화가 다음 세션의 꼬리에
    실리는 순간** 가짜 경계가 된다. 실제로 세 번 났고 세 번 다 「블록이 오염됐다」는 오보로
    이어졌다 — 문제를 설명한 기록이 다음 측정을 망가뜨리는 자기재생산 고리다.

    저장 측과 **같은 규칙을 쓴다**(`detail.defuse_boundary_lines`). 규칙이 두 벌이면 어느
    쪽이 무엇을 막는지 아무도 모르고, 옛 저장본은 저장 측 방어가 없던 시절 것이라 재개
    쪽에도 같은 방어가 필요하다.
    """
    return detail.defuse_boundary_lines(value)


def _decision_projection(resolved, topic: str) -> dict:
    """**대장 스냅샷이 확정한 재개 투영본을 고른다.** 여기서는 재판정하지 않는다.

    최신판·생사·완전성·공백은 `_decision_ledger_snapshot()` 안에서 함께 확정된다.
    스냅샷 호출 자체가 실패했을 때만 빈 **불완전** 투영으로 닫는다.
    """
    try:
        snapshot = _decision_ledger_snapshot(resolved)
    except Exception:
        return {"items": [], "span": None, "complete": False}
    return snapshot["resume"].get(topic, {
        "items": [], "span": None,
        "complete": topic not in snapshot["topology"]["incomplete_topics"]})


def _format_decision_gaps(gaps: list[int], lang: str = "ko") -> tuple[str, str]:
    """연속된 빈 결정 번호를 구간으로 압축한다. `(건수 문자열, 구간 문자열)`을 반환한다.

    단일 번호는 `D52`, 2개 이상 연속은 `D52~D7100`(en: `D52-D7100`)으로 묶는다.
    """
    nums = sorted(set(int(n) for n in gaps))
    if not nums:
        return "0", ""
    sep = "-" if lang == "en" else "~"
    ranges: list[str] = []
    start = prev = nums[0]
    for n in nums[1:]:
        if n == prev + 1:
            prev = n
        else:
            ranges.append(f"D{start}" if start == prev else f"D{start}{sep}D{prev}")
            start = prev = n
    ranges.append(f"D{start}" if start == prev else f"D{start}{sep}D{prev}")
    return f"{len(nums):,}", ", ".join(ranges)


def _render_decisions(projection: dict, lang: str, counted: bool = False) -> str:
    """**투영본을 표시만 한다.** 사슬을 걷지 않고, 최신판을 고르지 않고, 생사를 추론하지
    않고, ID 를 해석하지 않고, 예외를 잡아 빈 자료구조에 의미를 부여하지 않는다.

    새 사례가 생기면 여기에 조건을 덧대지 말고 **그것이 대장의 새 도메인 상태인지
    기존 상태의 표시 변경인지 먼저 판정한다**(기획 v7 §4.6). 전자는 투영 계약에서,
    후자는 적재 목록 표에서 처리한다.
    """
    items, span, complete = projection["items"], projection["span"], projection["complete"]
    if not items:
        # 「완전하고 0건」과 「읽지 못해 0건」은 다른 결과다.
        return messages.msg("resume_none_recorded" if complete
                            else "resume_decisions_incomplete", lang)

    parts = []
    if span:
        # 동결 저장 형식에는 숫자 공백의 원인을 증명하는 source manifest가 없다.
        # `complete`를 원인 보증으로 재사용하지 않고 모든 공백을 미분류로 표시한다.
        key = ("resume_decision_span" if not span["gaps"]
               else "resume_decision_gaps_unproven")
        gap_count, gaps_text = _format_decision_gaps(span["gaps"], lang)
        parts.append(messages.msg(
            key, lang, total=len(items), first=span["first"], last=span["last"],
            gap_count=gap_count, gaps=gaps_text))
    if not complete:
        parts.append(messages.msg("resume_decisions_incomplete", lang))

    # 죽은 결정은 수만 싣는다(R16-H2 S6) — 목록은 `negative` 가 낸다. 살아 있는 결정
    # 머리줄의 「앞 결정을 죽이는 관계」 나열도 수로 줄인다(S7). 투영은 건드리지 않는다.
    # `counted` 는 필독 원칙 문서가 실린 재개다(R16-H3 S1) — 판단 기준이 그 문서이므로 살아
    # 있는 결정·판정 불가 결정도 수만 싣는다. 총건수·빈 번호·불완전 경고·죽은 결정 줄은 같다(S2).
    compact = None if counted else (lambda i: _compact_kill_relations(i["display"], lang))
    for key, state, line_of in (
            ("resume_decisions_alive_counted" if counted else "resume_decisions_alive",
             "alive", compact),
            ("resume_decisions_unknown_counted" if counted else "resume_decisions_unknown",
             "unknown", compact),
            ("resume_decisions_dead", "dead", None),
    ):
        group = [i for i in items if i["state"] == state]
        if group:
            head = messages.msg(key, lang, count=len(group))
            parts.append(head if line_of is None
                         else head + "\n" + "\n".join(line_of(i) for i in group))
    return "\n\n".join(part for part in parts if part)


#: 머리줄에서 앞 결정을 죽이는 관계 하나 — 파서(`detail._RELATION_RE`)와 같은 대상 문법.
_KILL_RELATION_RE = re.compile(
    r"\s*\b(?:" + "|".join(detail.RELATION_KILLS) + r")\s*[:：]\s*[^\s,)\]]+\s*,?")


def _compact_kill_relations(display: str, lang: str) -> str:
    """머리줄의 REVERSES/SUPERSEDES/ABANDONS/RETRIES 나열을 「앞 결정 N건 대체」로 줄인다.

    한 결정이 앞 결정 수백 건을 대체하면 머리줄 하나가 수 KB 가 된다(video-studio D358
    실측 219건·8.5KB). 다른 관계와 머리줄 아래 줄은 그대로 둔다. 없으면 바이트 그대로.
    """
    head, sep, rest = display.partition("\n")
    count = len(_KILL_RELATION_RE.findall(head))
    if not count:
        return display
    head = _KILL_RELATION_RE.sub("", head)
    head = re.sub(r",\s*\)", ")", re.sub(r"\(\s+", "(", head))
    head = re.sub(r"\s*\(\s*\)", "", head).rstrip()
    return (head + " " + messages.msg("resume_decision_kills_compacted", lang, count=count)
            + sep + rest)


#: 출처 부분 바로 뒤에서 다른 문서를 가리키는 상시 규율 머리줄(R16-H3 §4-b).
#: `- **<ID>** — 출처: <UID …> · user → <대상> …` — 저장 경로는 이 꼴을 만들지 않는다. 손으로
#: 고친 옛 본문이 승계로 이어진 것이다. 출처 뒤가 아닌 자리의 화살표는 가리킴이 아니다.
_STANDING_POINTER_RE = re.compile(r"^- \*\*[^*\r\n]+\*\* — 출처: [^\r\n]*? · user → \S")


def _drop_standing_pointers(items: list[str]) -> tuple[list[str], int]:
    """빈 줄을 빼고 머리줄 하나뿐인 가리킴 항목을 뺀다. `(남은 항목, 뺀 수)`."""
    kept: list[str] = []
    dropped = 0
    for text in items:
        lines = [line for line in text.split("\n") if line.strip()]
        if len(lines) == 1 and _STANDING_POINTER_RE.match(lines[0]):
            dropped += 1
            continue
        kept.append(text)
    return kept, dropped


#: 상시 규율 항목 안의 해석 줄 머리(R18 S2). 저장 언어와 재개 언어가 다를 수 있어 둘 다 건다.
_STANDING_READING_PREFIXES = tuple("  " + messages.msg("decision_interp_prefix", lang)
                                   for lang in ("ko", "en"))


def _drop_standing_readings(items: list[str]) -> tuple[list[str], int]:
    """항목마다 「해석(비권위)」 줄만 뺀다. 사용자 원문(`>` 줄)과 머리줄은 그대로. `(항목, 뺀 줄 수)`."""
    out: list[str] = []
    dropped = 0
    for text in items:
        lines = text.split("\n")
        kept = [line for line in lines if not line.startswith(_STANDING_READING_PREFIXES)]
        dropped += len(lines) - len(kept)
        out.append("\n".join(kept))
    return out, dropped


def _changed_paths_text(paths: list[str] | None, lang: str) -> str:
    """화면용 변경 경로 문자열. 앞 상한개만 싣고 나머지는 개수로 줄인다.

    `None` 은 **알 수 없음**이다(Git 이 아님·`git status` 실패, R14-H1 S4). 확인된 0건(`[]`)과
    같은 「없음」으로 찍으면 변경을 보지 못한 재개가 변경이 없다고 단정한다.
    """
    if paths is None:
        return messages.msg("resume_changed_paths_unknown", lang)
    if not paths:
        return messages.msg("resume_none", lang)
    shown = ", ".join(paths[:_RESUME_PATH_SHOW_LIMIT])
    more = len(paths) - _RESUME_PATH_SHOW_LIMIT
    if more <= 0:
        return shown
    return messages.msg("resume_changed_paths_more", lang, shown=shown, more=more)


def resume_directives(project_name: str, topic: str, lang: str, *, project_root: str,
                      standing_block: str = "", active_constraints: str = "",
                      intent_block: str = "", exact_block: str = "",
                      recap_block: str = "", dialogue_block: str = "",
                      verification_block: str = "", decisions_block: str = "",
                      open_block: str = "", blockers_block: str = "",
                      detail_path: str = "",
                      saved_git: str = "unknown", state_relation: str = "unknown",
                      live_changed_paths: list[str] | None = None,
                      trust_markers: list[str] | None = None,
                      constraint_paths: list[str] | None = None,
                      must_read: list[tuple[str, str]] | None = None,
                      first_steps: tuple[str, str] | None = None,
                      principle_items: list[str] | None = None,
                      ledger_candidates: str | None = None,
                      decisions_counted: bool = False,
                      work_id: str = "") -> str:
    """재개 시점에 CLI 가 직접 내는 지시문. `cmd_resume` 결과의 `resume_directives`.

    save 가 만들어 세션이 중계하던 것을 여기로 옮겼다 — 중계 지점이 없으므로 줄어들 수 없고,
    저장본이 아니라 실행 시점의 문구가 나가므로 문구 개정이 옛 저장본에도 소급된다.

    v6은 이 문자열 자체를 전달 채널로 쓴다. 따라서 본문을 다시 요약하거나 자연어로
    해석하지 않고, 절 전문과 기계 관측값을 정해진 블록에 배치한다.

    **마지막 블록은 복명이다.** 뒤에 블록을 더 붙이면 「여기서 멈추고 지시를 기다린다」가
    마지막 줄이 아니게 되고, 재개가 다음 행동으로 미끄러진다.
    """
    # `live_changed_paths=None` 은 「알 수 없음」으로 그대로 둔다 — 빈 목록으로 접지 않는다.
    trust_markers = trust_markers or []
    constraint_paths = constraint_paths or []
    def source(label: str, value: str) -> str:
        if not value.strip():
            return ""
        return f"[{label}]\n{_defuse_block_markers(value.strip())}"

    authority = "\n\n".join(part for part in (
        source(messages.msg("resume_source_standing", lang), standing_block),
        source(messages.msg("resume_source_constraints", lang), active_constraints),
        source(messages.msg("resume_source_scope", lang), intent_block),
        source(messages.msg("resume_source_exact", lang), exact_block),
        # 「본문에서 읽어라」로 시키면 도구 호출이 붙고 결국 grep 으로 훑힌다.
        # 판정에 쓰는 절은 지시하지 않고 **적재**한다 — 같은 글자를 어차피 읽고
        # 있었으므로 총량은 그대로고 왕복만 사라진다(실측: 재개 1회 11~13회).
        source(messages.msg("resume_source_decisions", lang), decisions_block),
    ) if part) or messages.msg("resume_none_recorded", lang)
    # 규율을 「그대로 따른다」 블록에 실으면 재개 자체가 방아쇠가 된다(실측: 도구 46회).
    authority += "\n" + messages.msg("resume_standing_scope", lang)
    history = "\n\n".join(part for part in (
        source(messages.msg("resume_source_recap", lang), recap_block),
        source(messages.msg("resume_source_dialogue", lang), dialogue_block),
    ) if part) or messages.msg("resume_none_recorded", lang)
    changed = _changed_paths_text(live_changed_paths, lang)
    observation = "\n".join([
        messages.msg("resume_git_observation", lang, saved_git=saved_git,
                     state_relation=state_relation),
        messages.msg("resume_changed_paths", lang, paths=changed),
        source(messages.msg("resume_source_verification", lang), verification_block)
        or messages.msg("resume_verification_unknown", lang),
        source(messages.msg("resume_source_open", lang), open_block),
        source(messages.msg("resume_source_blockers", lang), blockers_block),
        *trust_markers,
    ])
    lines = [
        messages.msg("resume_block_scope", lang),
        messages.msg("resume_scope_guard", lang, project_name=project_name, topic=topic),
        # 저장하는 세션이 적어 둔 작업 식별자를 **그대로** 실어 나른다. 재개는 이 값을
        # 다시 판단하지 않는다 — 토픽에서 유추하면 틀린 값이 매 기록에 박힌다.
        (messages.msg("resume_work_id", lang, work_id=work_id) if work_id
         else messages.msg("resume_work_id_unknown", lang)),
        "",
        messages.msg("resume_block_authority", lang),
        authority,
        "",
        messages.msg("resume_block_history", lang),
        history,
        messages.msg("resume_history_caution", lang),
        "",
        messages.msg("resume_block_observation", lang),
        observation,
        messages.msg("resume_observation_caution", lang),
        "",
        messages.msg("resume_block_read", lang),
        # 결정을 건수만 실은 재개는 「Decisions 가 원문으로 실려 있다」고 말하지 않는다(R16-H3 S1).
        messages.msg("resume_read_instruction_counted" if decisions_counted
                     else "resume_read_instruction", lang, detail_path=detail_path,
                     constraint_paths=(", ".join(constraint_paths)
                                       if constraint_paths else messages.msg("resume_none", lang))),
        "",
        # 필독은 「가서 읽어라」가 아니라 **적재**한다(R16 S2) — 재개마다 원본에서 읽은 전문.
        *([messages.msg("resume_must_read_intro", lang),
           "\n\n".join(source(label, body) if label else body for label, body in must_read),
           ""] if must_read else []),
        # 원칙 후보(R17)는 필독 바로 뒤에 싣는다 — 방금 읽은 원칙과 견줄 수 있는 자리다. 권한
        # 블록(2)에 실으면 확인받지 않은 말이 지킬 규칙으로 읽힌다. 없으면 아무것도 싣지 않는다.
        # madi 대장 후보는 건수와 경로 한 줄만 저장본 후보 **뒤**에 싣는다(R17-H2).
        *([*([messages.msg("resume_principle_intro", lang, count=len(principle_items)),
              messages.msg("resume_principle_before_omitted", lang, detail_path=detail_path),
              _defuse_block_markers("\n".join(principle_items))] if principle_items else []),
           *([ledger_candidates] if ledger_candidates else []),
           ""] if principle_items or ledger_candidates else []),
        # 토픽의 FIRST-STEPS.md(R16-H2) — 이 재개에서 **실행하는** 유일한 블록. 없으면 아무것도 싣지
        # 않아 출력이 바이트까지 그대로다. 도구는 통솔을 모른다 — 파일이 있느냐만 본다.
        *([(source(*first_steps) if first_steps[0] else first_steps[1]), ""] if first_steps else []),
        # 세션 목록은 모델만 볼 수 있다. 비교 루트는 저장 머신 경로가 아닌 live 루트다.
        messages.msg("resume_chair_notice", lang, project_root=project_root,
                     project_name=project_name, topic=topic)
        + ("\n" + messages.msg("resume_chair_notice_first_steps", lang) if first_steps else ""),
        "",
        # 복명이 **마지막 블록**이다. 뒤에 블록을 더 붙이면 「여기서 멈추고 지시를
        # 기다린다」가 마지막 줄이 아니게 되고, 그 자리에 있던 로그 언어 안내가
        # 재개의 끝맺음을 덮었다. 옛 판(v6)도 복명 문단으로 끝났고 그래서 재개가
        # 다음 행동으로 미끄러지지 않았다 — 로그 언어는 복명 슬롯 꼬리로 옮겼다.
        messages.msg("resume_block_ack_first_steps" if first_steps else "resume_block_ack", lang),
        _ack_slots(lang, bool(first_steps), bool(principle_items), decisions_counted),
    ]
    return "\n".join(lines)


def _ack_slots(lang: str, first_steps: bool, principles_open: bool = False,
               decisions_counted: bool = False) -> str:
    """복명 칸. FIRST-STEPS 가 있으면 마지막 문단만 「그 블록을 같은 턴에 실행한다」로 바꾼다(R16-H2).

    저장본에 열린 원칙 후보가 있으면 마지막 문단 앞에 사용자 확인 요청 문단을 더한다(R17). madi 대장
    후보는 건수만 실리므로 이 요청을 부르지 않는다(R17-H2). 멈춤이 마지막인 것은 그대로다.
    """
    slots = messages.msg("resume_ack_slots", lang)
    if decisions_counted:
        # ④ 는 가운데 문단이라 끝 문단 갈아 끼우기를 못 쓴다 — ④ 에서 ⑤ 앞까지를 바꾼다(R16-H3 S4).
        start = slots.find("④")
        end = slots.find("⑤", start)
        if start < 0 or end < 0 or slots.count("④") != 1:
            raise ValueError("resume_ack_slots 에서 ④ 문단을 한 번에 찾지 못했다")
        slots = slots[:start] + messages.msg("resume_ack_decisions_counted", lang) + slots[end:]
    if not first_steps and not principles_open:
        return slots
    stop = messages.msg("resume_ack_stop", lang)
    if not slots.endswith(stop):
        raise ValueError("resume_ack_slots 가 resume_ack_stop 으로 끝나지 않는다")
    return (slots[:-len(stop)]
            + (messages.msg("resume_ack_principles", lang) + "\n\n" if principles_open else "")
            + (messages.msg("resume_ack_stop_first_steps", lang) if first_steps else stop))


#: madi 대장이 그리는 원칙 후보 화면(R17 reopen · madi R83j). 후보가 없으면 파일이 없다.
_LEDGER_CANDIDATES = Path(".madi") / "ledger" / "principle-candidates.md"


def _ledger_candidates(resolved: str, lang: str) -> str | None:
    """프로젝트 madi 대장 원칙 후보의 건수와 경로 한 줄(R17-H2). 파일이 없거나 비면 `None`.

    전문은 싣지 않는다 — 사용자와 원칙을 확인할 때 연다(D70). 건수는 제목 줄의 수와 항목 수가 같을
    때만 적고, 아니면 경로만 싣는다. 도구는 madi 명령을 모른다(D71).
    """
    path = Path(resolved) / _LEDGER_CANDIDATES
    if not path.is_file():
        return None
    rel = _rel(resolved, path)
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        return messages.msg("resume_ledger_candidates_unreadable", lang, path=rel,
                            reason=f"{type(exc).__name__}: {exc}")
    if not text.strip():
        return None
    title = re.search(r"(?m)^# 원칙 후보 ([0-9]+)건", text)
    items = len(re.findall(r"(?m)^### ", text))
    count = (messages.msg("resume_ledger_candidates_count", lang, count=items)
             if title and int(title.group(1)) == items else "")
    return messages.msg("resume_ledger_candidates", lang, count=count, path=rel)


#: 토픽 폴더의 첫 단계 파일(R16-H2). 저장본 정규식(`detail._BODY_FILE_RE`)에 걸리지 않는 이름이다.
_FIRST_STEPS = "FIRST-STEPS.md"


def _first_steps(tdir: Path, resolved: str, lang: str) -> tuple[str, str] | None:
    """토픽 폴더의 `FIRST-STEPS.md` — `(라벨, 원문)`, 못 읽으면 `("", 이유 한 줄)`, 없으면 `None`."""
    path = tdir / _FIRST_STEPS
    if not path.is_file():
        return None
    rel = _rel(resolved, path)
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return ("", messages.msg("resume_first_steps_unreadable", lang, path=rel,
                                 reason=f"{type(exc).__name__}: {exc}"))
    if not text.strip():
        return ("", messages.msg("resume_first_steps_unreadable", lang, path=rel,
                                 reason=messages.msg("resume_first_steps_empty", lang)))
    return (messages.msg("resume_source_first_steps", lang, path=rel), text)


def _save_report(topic: str, status: str, project_name: str, detail_path: str,
                 resume_prompt: str, warnings: list[str], lang: str) -> str:
    """사용자에게 보여줄 완성 보고. 어댑터는 이 문자열을 그대로 출력한다(자유서술 금지)."""
    lines = [
        messages.msg("save_report_title", lang, topic=topic, status=status),
        messages.msg("save_report_project", lang, project_name=project_name),
        messages.msg("save_report_detail", lang, detail_path=detail_path),
        "",
        messages.msg("save_report_next", lang),
        "",
        "```text",
        resume_prompt,
        "```",
    ]
    if warnings:
        lines += ["", messages.msg("warnings_header", lang)]
        lines += [f"- {w}" for w in warnings]
    return "\n".join(lines)


def _conflict_report(topic: str, project_name: str, detail_path: str, other: str | None,
                     warnings: list[str], lang: str) -> str:
    """동시 저장 충돌 보고. 신규 본문은 보존됐고 포인터 갱신만 중단된 상태."""
    other_label = other or messages.msg("conflict_none", lang)
    lines = [
        messages.msg("conflict_title", lang, topic=topic),
        messages.msg("conflict_project", lang, project_name=project_name),
        messages.msg("conflict_new_body", lang, detail_path=detail_path),
        messages.msg("conflict_existing_latest", lang, other=other_label),
        "",
        messages.msg("conflict_tail", lang),
    ]
    if warnings:
        lines += ["", messages.msg("warnings_header", lang)]
        lines += [f"- {w}" for w in warnings]
    return "\n".join(lines)


#: Claude Code 가 자기 세션에 붙이는 값(R9-H2 S2). 전사 파일명과 같은 축이다 — 실측으로
#: 앱 세션(`CLAUDE_CODE_HOST_SESSION_ID`, `local_…`)과 훅이 찍는 값은 다른 축이었고,
#: 어댑터에 쓸 값을 예시로 적어 뒀는데도 다른 축의 값이 두 번 넘어왔다(기획 4-d).
_CLAUDE_SESSION_ENV = "CLAUDE_CODE_SESSION_ID"


_ANTIGRAVITY_SESSION_ENV = "ANTIGRAVITY_CONVERSATION_ID"


def _transcript_format(payload: dict) -> str:
    """저장이 읽을 전사 형식. `source` 가 antigravity 면 형식 값과 무관하게 그것이다 —
    기본값이 `claude` 라 둘이 갈리면 다른 호스트의 전사를 찾는다."""
    if str(payload.get("source") or "").strip() == "antigravity":
        return "antigravity"
    return payload.get("transcript_format", "claude")


def _session_axis(passed, fmt="claude", source=None) -> tuple[str | None, str | None]:
    """대장·`writer_session` 이 쓸 세션 값과, 넘어왔지만 **쓰지 않은** 값.

    **호스트가 세션에 붙인 값이 넘어온 값을 이긴다.** 넘길 값을 고르게 두면 틀리게 고를
    수 있고, 실제로 두 번 그랬다. 호스트가 준 값은 고를 것이 아니므로 코어가 직접 읽는다.
    이긴 값이 넘어온 값과 다르면 둘째 값으로 돌려준다 — 호출자가 경고에 두 값을 함께
    남긴다(S3). 조용히 갈아 끼우면 어댑터가 틀린 값을 넘긴다는 사실이 다시 안 보인다.

    **Claude 전사를 읽는 Claude Code 저장만** 이 값을 읽는다. Codex 는 전사 경로를 DB
    조회로 얻어 넘기고 세션 값도 자기 축(`CODEX_THREAD_ID`)이다 — Claude Code 가 띄운
    Codex 는 이 변수를 물려받으므로, 형식과 출처로 가르지 않으면 부모 세션의 값이 Codex
    저장본에 박힌다.

    호스트 값이 없으면 지금까지와 같다 — 넘어온 값을 쓴다.
    """
    passed = str(passed).strip() if passed else ""
    host = ""
    if fmt == "claude" and str(source or "claude-code").strip() != "codex":
        host = (os.environ.get(_CLAUDE_SESSION_ENV) or "").strip()
    elif fmt == "antigravity":
        host = (os.environ.get(_ANTIGRAVITY_SESSION_ENV) or "").strip()
    if host:
        return host, (passed if passed and passed != host else None)
    return passed or None, None


def _session_warning(used: str, overridden: str, lang: str, fmt: str = "claude") -> str:
    """S3 — 넘어온 값과 실제로 쓴 값을 **함께** 싣는다. 한쪽만 적으면 어긋남이 안 보인다."""
    return messages.msg("warn_session_overridden", lang,
                        passed=detail.sanitize_line(overridden),
                        used=detail.sanitize_line(used),
                        env=_ANTIGRAVITY_SESSION_ENV if fmt == "antigravity"
                        else _CLAUDE_SESSION_ENV)


def _save_transcripts(payload: dict, cwd: str,
                      session: str | None = None) -> tuple[list, list[dict]]:
    """저장 payload 가 가리키는 전사 **전부**와 못 이은 사유. 없으면 `([], [])`.

    **저장 경로에서 전사를 여는 자리는 여기 하나다.** 대장·저작 모델·손상 줄 계수·
    대화 꼬리가 각각 파일을 열던 것을 모았다. 넷이 따로 열면 「이 세션의 전사가
    무엇인가」가 바뀔 때 한 곳씩 고치게 되고, **이 코드가 그 방식으로 같은 실패를
    다섯 번 냈다** — 큐 채널 미독(6건 유실) · `content` 배열 형태 미독 · 큐 채널이
    대화 꼬리에서만 빠짐(7건) · 압축 재개문이 변곡점을 지어냄. 자동압축이 대화를
    가르는 것이 여섯 번째다.

    `session` 은 `cmd_save` 가 `_session_axis` 로 정한 값이다. 안 주면 여기서 같은
    함수로 정한다 — 전사를 찾는 값과 `writer_session` 에 적는 값이 갈리지 않게.

    세션 값이 없으면 **조용히 빈 목록**이다 — 저장을 막지 않는다. 전사를 찾다 못
    찾았으면 빈 목록과 **시도한 경로를 실은 사유 한 건**이다(경계 ②). 저장은 계속하되
    그 사유가 저장 산출의 경고로 나간다 — 호스트가 세션 값을 주면 대장이 없어도
    `writer_session` 이 차므로, 그 값만으로는 대장이 없었다는 것이 안 보인다.
    """
    fmt = _transcript_format(payload)
    if session is None:
        session, _ = _session_axis(payload.get("session_id"), fmt, payload.get("source"))
    # Antigravity 는 넘겨받은 경로만으로도 읽는다 — 세션 값은 경로를 찾는 데만 쓴다.
    if not session and not (fmt == "antigravity" and payload.get("transcript")):
        return [], []
    try:
        path = transcript_mod.derive_transcript_path(
            session, cwd, payload.get("transcript"), fmt)
    except transcript_mod.TranscriptNotFound as exc:
        return [], [{"reason": "transcript_not_found", "session": session,
                     "tried": list(exc.tried), "logical_parent": "", "trigger": None,
                     "after": ""}]
    return transcript_mod.compact_chain(path, fmt=fmt)


def _measured_writer_model(chain: list, payload: dict) -> str | None:
    """저작 모델을 트랜스크립트에서 실측한다. 대장을 위해 이미 읽는 파일이라 공짜다.

    **체인의 마지막 전사만 본다.** 「마지막 값을 쓴다 — 저장을 실행한 모델이
    저자」가 그 함수의 계약이므로, 앞 구간까지 넓히면 오히려 계약이 깨진다.
    목록을 받는 것과 어디까지 보는가는 다른 축이다.
    """
    if not chain:
        return None
    return transcript_mod.measure_writer_model(
        chain[-1], _transcript_format(payload))


def _save_reading(chain: list, payload: dict) -> dict:
    """저장이 쓰는 전사 판독 — 대장·꼬리·손상·읽기 실패를 **한 번에** 낸다.

    넷을 따로 구하면 읽기 실패 처리가 갈린다. 실제로 갈렸었다 — 대장은 예외를 올려
    **저장 명령 전체를 죽였고**(앞 전사가 잠기면 핸드오프를 아예 못 남긴다), 손상 줄
    계수는 못 읽은 파일을 0으로 세어 게이트를 통과시켰고, 대화 꼬리는 조용히 건너뛰어
    결손을 감췄다. 한 자리에서 읽으면 **못 읽은 것이 이름으로 남고** 소비자들이 같은
    범위를 본다.
    """
    if not chain:
        return {"rows": [], "tail": [], "malformed": 0, "unreadable": [],
                "human_total": 0, "input_total": 0}
    return transcript_mod.read_session(
        chain,
        transcript_mod.parse_ts(payload.get("covers_from")),
        fmt=_transcript_format(payload),
    )


def _no_readable_input(chain: list, reading: dict) -> bool:
    """전사를 찾아 읽었는데 **전사 전체**에서 입력이 0건인가(R9-H2 S5).

    저장과 `utterances` 가 이 한 함수로 가른다 — 둘이 따로 정하면 어댑터가 받는 대장과
    저장이 서로 다른 판정을 낸다. 델타 구간에 새 발화가 없는 것은 해당하지 않는다
    (`input_total` 이 `since` 로 자르기 전 값이다). 읽은 전사가 하나도 없으면 이것도
    해당하지 않는다 — 못 찾음·못 읽음은 이미 자기 경고를 낸다.
    """
    if not chain or len(reading["unreadable"]) >= len(chain):
        return False
    return reading.get("input_total", 0) == 0


def _save_manifest(chain: list, payload: dict) -> list[dict]:
    """저장 시점에 **CLI 가 직접** 발화 대장을 다시 뽑는다. 없으면 빈 목록.

    어댑터가 개수를 신고하게 두지 않는 이유는 하나다 — 신고는 이 프로젝트에서 세 번 깨졌다
    (금지어 우회 3회 · Haiku 의 허위 개수 · 변곡점 7개). 대장도 밀도도 코어가 센다.

    세션 값이 없거나(옛 어댑터·런타임 미제공) 전사를 못 찾으면 대장 검사와 밀도 줄을
    **건너뛴다** — 저장을 막지는 않는다. 전수 보증이 없다는 사실은 본문의 대장 절이
    드러내고 재개가 그것을 읽어 표식을 단다. `writer_session` 은 그 표지가 못 된다 —
    호스트가 세션 값을 주면 대장이 없어도 찬다(R9-H2 S2).

    **어댑터가 `utterances` 로 받는 대장과 같은 범위를 봐야 한다.** 둘이 갈리면
    같은 번호가 서로 다른 발화를 가리키고, 코어가 넣는 지문과 어댑터가 넘긴 처분이
    딴 발화 얘기가 된다 — 실측으로 60건 대 262건까지 벌어졌다.
    """
    return _save_reading(chain, payload)["rows"]


def _merge_ledger(manifest: list[dict], disposals: list) -> list[dict]:
    """대장(코어가 뽑은 발화) + 처분(어댑터가 넘긴 배열) → 렌더·검사용 행 목록.

    **지문은 코어가 넣는다.** 어댑터가 지문을 다시 적게 하면 옮겨 적다 바뀌고, 그러면
    「원문 그대로」가 깨진 걸 아무도 모른다. 어댑터가 넘기는 것은 `uid`·`section`·`note` 뿐이다.

    순서는 **대장 순서**(=시간순)를 따른다. 어댑터가 넘긴 순서를 쓰면 정렬이 어댑터 손에 간다.
    """
    by_uid = {}
    for row in disposals:
        if isinstance(row, dict) and row.get("uid"):
            by_uid[str(row["uid"]).strip()] = row
    out = []
    for entry in manifest:
        placed = by_uid.get(entry["uid"], {})
        out.append({
            "uid": entry["uid"],
            "kind": entry["kind"],
            # 대화 꼬리와 잇는 값. 렌더에는 안 쓰이지만 요약 구간 계산이 쓴다.
            "record": entry.get("record"),
            "excerpt": transcript_mod.excerpt(entry["text"]),
            # 공백을 접은 길이. `없음` 처분에 이유가 필요한지 가르는 값이라 검사에 쓴다.
            "length": len(" ".join(entry["text"].split())),
            "section": str(placed.get("section") or "").strip(),
            "note": str(placed.get("note") or "").strip(),
        })
    return out


def _check_ledger(manifest: list[dict], ledger: list[dict], sections: dict) -> list[dict]:
    """처분 대장을 **센다.** 의미는 판정하지 않는다.

    구조화 배열로 받으므로 파싱이 없다 — 마크다운을 정규식으로 훑던 검사가 형식이 바뀔 때마다
    조용히 안 돌던 사고를 두 번 냈다(표 전용 검사가 목록에서 무력, 앵커 수로 뭉침을 잡으려다 헛짚음).

    검사 넷:
    - `ledger_uid_missing` — 처분되지 않은 UID
    - `ledger_bad_destination` — 목적지가 절 이름도 `없음` 도 아니다
    - `ledger_empty_target` — 지목한 절이 실제로 비어 있다(가리키기만 하고 안 썼다)
    - `ledger_note_missing` — 절에 담았다면서 무엇이 남았는지 안 적었다

    **`없음` 은 거부하지 않는다.** 비율만 밀도 줄에 박아 보이게 한다 — 거부하면 우회를 유도한다.
    """
    problems: list[dict] = []
    valid = set(detail.LEDGER_DESTINATIONS)
    key_of = {name: key for key, name in _SECTION_HEADINGS.items()}

    for row in ledger:
        uid, section = row["uid"], row["section"]
        if not section:
            problems.append({"code": "ledger_uid_missing", "uid": uid})
            continue
        if section == detail.LEDGER_NONE:
            # **`없음` 은 전부 이유를 적는다. 길이 면제는 없다.**
            #
            # 길이 문턱(20자 → 10자)은 전제가 틀렸다 — 방향이 크게 꺾이는 말이 가장 짧기 쉽다.
            # 짧을수록 덜 중요하다는 가정은 **가장 중요한 부류를 정확히 면제**한다.
            # `멈춰.`·`아니`·`취소` 가 전부 문턱 아래다.
            #
            # 그래서 문턱을 없앤다. 검사가 하나 줄고 미승인 상수도 사라진다 —
            # 조항을 키운 게 아니라 **없애서** 고친 것이다.
            if not row["note"]:
                problems.append({"code": "ledger_none_reason_missing", "uid": uid,
                                 "found": f"{row['length']}자"})
            continue
        if section not in valid:
            problems.append({"code": "ledger_bad_destination", "uid": uid, "found": section})
            continue
        if not (sections.get(key_of[section]) or "").strip():
            problems.append({"code": "ledger_empty_target", "uid": uid, "found": section})
        if not row["note"]:
            problems.append({"code": "ledger_note_missing", "uid": uid, "found": section})
    return problems


def _is_placeholder(block: str, message_key: str) -> bool:
    """그 절이 기본 placeholder 그대로인가. 언어를 모를 수 있어 전 언어와 대조한다."""
    text = block.strip()
    return any(text == messages.msg(message_key, lang).strip()
               for lang in messages.SUPPORTED_LANGS)


def _chain_bodies(root: str, include_archived: bool = False):
    """**LATEST 체인에 이어진 본문만** 낸다. (topic, archived, path) 튜플.

    동시 저장에서 진 저장본은 파일이 남지만 `LATEST.md` 에 못 들어간다. 그 고아 본문까지
    색인이 훑으면 **서로 다른 두 결정이 같은 ID 를 갖게 되어 색인이 돌이킬 수 없이 꼬인다**
    (외부 리뷰 R8-004). 체인만 따라가면 진 쪽이 자연히 빠진다.

    한 세션을 여러 번 저장한 **정상 중복은 그대로 남는다** — 그건 체인 안에 있다.
    합치지 않는다는 규칙(판단 배제)은 바뀌지 않는다.
    """
    for tdir, topic, archived in detail.iter_topic_dirs(root, include_archived):
        target = detail.read_latest_target(tdir)
        seen: set[str] = set()
        while target and target not in seen:
            seen.add(target)
            path = tdir / target
            if not path.exists():
                break
            yield topic, archived, path
            try:
                front, _ = detail.parse_frontmatter(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError):
                break
            prev = front.get("prev")
            target = prev if prev and prev != "null" else None


def _chain_walk(root: str, include_archived: bool = False):
    """LATEST 사슬을 **한 번 읽고**, 읽은 본문과 멈춘 이유를 함께 낸다.

    반환하는 ``bodies`` 는 ``(topic, archived, path, front, body)``다. 판독 뒤 파일을
    다시 읽지 않으므로 topology와 표시·생사가 서로 다른 바이트에서 만들어지지 않는다.

    포인터 없는 레거시 본문형 ``LATEST.md``는 그 파일 자체를 본문으로 읽는다. 반면 별도
    본문 판본이 있는데 포인터를 해석할 수 없으면 도달해야 할 체인 머리가 끊긴 것이다.
    동시 저장 패자(포인터가 정상인 상태의 고아 파일)는 계속 의도적으로 제외한다.
    """
    bodies: list[tuple] = []
    # `incomplete_topics` 는 파생이 아니라 **판독자가 아는 사실**이다. 소비자가
    # 문자열 `"<topic>/<file>"` 을 되파싱하면 토픽명 규칙에 묶인다.
    topology = {"broken_links": [], "unreadable": [], "cycles": [],
                "incomplete_topics": set()}
    for tdir, topic, archived in detail.iter_topic_dirs(root, include_archived):
        latest_path = tdir / "LATEST.md"
        if not latest_path.exists():
            # `.handoff/` 아래의 증거·판본 디렉터리는 토픽이 아니다.
            continue
        try:
            latest_text = latest_path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            topology["unreadable"].append(f"{topic}/LATEST.md")
            topology["incomplete_topics"].add(topic)
            continue

        target = detail.parse_latest_target(latest_text)
        seen: set[str] = set()
        if target is None:
            # 포인터 없는 LATEST는 지원되는 레거시 본문형이다. 다만 별도 판본이 이미
            # 존재하면 cmd_resume의 orphan 경고와 같은 상태 — 체인 머리를 증명 못 한다.
            if any(detail._BODY_FILE_RE.match(path.name)
                   for path in tdir.glob("*.md")):
                topology["broken_links"].append(f"{topic}/LATEST.md")
                topology["incomplete_topics"].add(topic)
            front, body = detail.parse_frontmatter(latest_text)
            bodies.append((topic, archived, latest_path, front, body))
            seen.add("LATEST.md")
            prev = front.get("prev")
            target = prev if prev and prev != "null" else None

        while target:
            if target in seen:
                topology["cycles"].append(f"{topic}/{target}")
                topology["incomplete_topics"].add(topic)
                break
            seen.add(target)
            path = tdir / target
            if not path.exists():
                # 사슬이 가리키는데 없다 — 그 앞 판이 전부 도달 불가다.
                topology["broken_links"].append(f"{topic}/{target}")
                topology["incomplete_topics"].add(topic)
                break
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                topology["unreadable"].append(f"{topic}/{target}")
                topology["incomplete_topics"].add(topic)
                break
            front, body = detail.parse_frontmatter(text)
            bodies.append((topic, archived, path, front, body))
            prev = front.get("prev")
            target = prev if prev and prev != "null" else None
    # `topology` 는 공개 명령 `decisions` 가 JSON 으로 그대로 낸다.
    topology["incomplete_topics"] = sorted(topology["incomplete_topics"])
    return bodies, topology


def _decision_ledger_snapshot(root, include_archived: bool = False) -> dict:
    """**결정 대장의 무결성 인식 스냅샷.** 같은 읽기에서 두 보기를 함께 낸다.

    - `rows` — 전체 이력 보기(중복 제거 없음). `cmd_decisions` 가 쓴다
    - `resume` — 토픽별 현재판·생사·공백 투영. 재개가 그대로 쓴다
    - `topology` — 왜 사슬이 멈췄는가
    - `complete` — 위 셋이 전부 온전한가

    **두 소비자가 각자 사슬을 걷지 않는다.** 앞 판은 재개가 사슬을 직접 걷고 색인을 따로
    불러 ID 로 접합했는데, 그러면 「최신판·생사·완전성이 바뀌면 어디를 고치나」의 답이
    둘이 된다(sol 지적). 여기가 유일한 주소다.
    """
    bodies, topology = _chain_walk(root, include_archived)
    rows: list[dict] = []
    latest: dict[str, dict] = {}
    order: list[str] = []

    for topic, archived, path, front, body in bodies:
        created = front.get("created") or ""
        # 사고도 관계 토큰을 쓴다(기획 §7-bis) — 재발은 `RETRIES`, 해결은 `RESOLVES`.
        for heading in ("Decisions", "Unapproved Proposals", "Incidents"):
            block = detail.extract_section_block(body, heading)
            if not block:
                continue
            parser = (detail.parse_incident_records
                      if heading == "Incidents" else detail.parse_decisions)
            for parsed in parser(block):
                item = {key: parsed[key]
                        for key in ("id", "text", "full_text", "owner", "relations")}
                rows.append({"created": created, "topic": topic, "archived": archived,
                             "section": heading, "source": _rel(root, path), **item})
        # 재개용 표시 내용 — 체인은 최신순이므로 첫 등장이 최신판이다.
        for did, rendered in _split_rendered_items(
                detail.extract_section_block(body, "Decisions")):
            if did and did not in latest:
                latest[did] = {
                    "topic": topic,
                    # 인용 원문은 여기서 빠진다. 소비자가 Markdown 을 다시 파싱하지 않는다.
                    "display": "\n".join(line for line in rendered.splitlines()
                                          if not line.lstrip().startswith(">")),
                }
                order.append(did)

    rows.sort(key=lambda r: (r["created"], r["id"]))

    # 역방향 파생: 누가 나를 가리켰나. 가리킨 쪽의 `created` 가 있어야 **시간순**으로
    # 최종 상태를 정할 수 있다.
    incoming: dict[str, list[dict]] = {}
    for row in rows:
        for rel in row["relations"]:
            incoming.setdefault(rel["target"], []).append(
                {"token": rel["token"], "from": row["id"], "created": row["created"],
                 **({"note": rel["note"]} if rel.get("note") else {})})

    terminal = ("RESOLVES",) + detail.RELATION_KILLS
    for row in rows:
        row["incoming"] = sorted(incoming.get(row["id"], []),
                                 key=lambda r: (r["created"], r["from"]))
        row["resolved_by"] = [r["from"] for r in row["incoming"] if r["token"] == "RESOLVES"]

        # **가장 나중의 종결 관계가 이긴다.** 우선순위를 고정하면 둘 다 틀린다 —
        # `RETRIES → RESOLVES` 면 resolved 가 맞고, `RESOLVES → ABANDONS` 면 dead 가 맞다.
        last = None
        for rel in row["incoming"]:
            if rel["token"] in terminal:
                last = rel["token"]
        row["state"] = ("resolved" if last == "RESOLVES"
                        else "dead" if last else "alive")

    by_id = {row["id"]: row for row in rows}
    complete = not (topology["broken_links"] or topology["unreadable"]
                    or topology["cycles"])

    # 대장이 보증한 값 → 재개가 쓰는 세 값. 모르는 값은 `unknown` 으로 보존한다.
    # 「dead가 아니므로 alive」 같은 부정 판정은 두지 않는다.
    liveness = {"alive": "alive", "resolved": "alive", "dead": "dead"}
    items_by_topic: dict[str, list[dict]] = {}
    for index, did in enumerate(order):
        current = latest[did]
        row = by_id.get(did)
        items_by_topic.setdefault(current["topic"], []).append({
            "id": did,
            "display": current["display"],
            "state": liveness.get((row or {}).get("state"), "unknown"),
            "killed_by": [f"{rel['token']} by {rel['from']}"
                          for rel in (row or {}).get("incoming", [])
                          if rel["token"] in detail.RELATION_KILLS],
            "order": index,
        })

    resume: dict[str, dict] = {}
    for topic, items in items_by_topic.items():
        nums = [int(match.group(1)) for match in
                (re.search(r"-D(\d+)$", item["id"]) for item in items) if match]
        span = None
        if nums:
            present = set(nums)
            span = {"first": min(nums), "last": max(nums),
                    "gaps": [n for n in range(1, max(nums) + 1)
                             if n not in present]}
        # **전역 `complete` 를 그대로 쓰지 않는다.** 다른 토픽이 깨졌다고 이 토픽의
        # 결정을 「확인되지 않은 항목」으로 낮춰 읽게 하면 거짓 경고다(로컬 리뷰 실측).
        resume[topic] = {"items": items, "span": span,
                         "complete": topic not in topology["incomplete_topics"]}

    return {"rows": rows, "resume": resume, "topology": topology,
            "complete": complete}


def _known_decision_ids(root: str) -> set[str]:
    """프로젝트에 이미 존재하는 결정·교훈·사고 ID. 참조 검증(P-05)의 사전이다."""
    out: set[str] = set()
    # **재개·색인과 같은 판독자를 쓴다.** 옛 판독자는 포인터 없는 레거시 본문형
    # `LATEST.md` 를 못 읽어 사전이 비었고, 그러면 저장 게이트가 **실재하는 관계
    # target 을 미지 ID 로 판정**했다(로컬 리뷰 실측). 본문도 이미 읽혀 온다.
    bodies, _topology = _chain_walk(root, include_archived=True)
    for _topic, _archived, _path, _front, body in bodies:
        for heading in ("Decisions", "Unapproved Proposals", "Lessons",
                        "Standing Directives", "Incidents"):
            block = detail.extract_section_block(body, heading)
            parser = (detail.parse_incident_records
                      if heading == "Incidents" else detail.parse_decisions)
            for item in parser(block):
                out.add(item["id"])
    return out


_LESSON_SLOTS = ("언제", "무엇", "왜", "증거", "대신")
_LESSON_HEAD_RE = re.compile(r"^###\s+(\S+)", re.MULTILINE)

#: 사고 대장 칸 (기획 §7-bis). 「잡은 것」은 값까지 검사한다.
_INCIDENT_SLOTS = ("증상", "원인", "수명", "잡은 것", "처방")
_INCIDENT_CATCHER_RE = re.compile(r"\*\*잡은 것\*\*\s*[:：]\s*([^\n]+)")


def _textless_human(row: dict) -> bool:
    """사람이 보냈지만 인용할 원문이 없는(이미지만 온) 대장 행인가.

    권위 집합에서 빠지는 이유가 「사람이 아님」이 아니므로 거부 코드를 따로 준다.
    """
    return row.get("kind") == "user" and bool(row.get("textless"))


def _split_decisions(payload: dict, project: str, topic: str, manifest: list[dict]):
    """구조화 결정 배열 → (사용자 결정, chair 제안, 인용표, 위반).

    **주체는 파생이지 입력이 아니다.** `source` 에 사용자 UID 가 있으면 `user`, 없으면
    `chair` 다. 모델이 `누가:` 를 쓸 필드가 없으므로 **주체 오기가 구조적으로 불가능**해진다
    (3회 재발한 결함의 절반이 여기였다 — chair 가 뒤집은 것을 `누가: 사용자` 로 귀속시켰다).

    반환 인용표는 UID → 원문. 모델이 옮겨 적지 않고 CLI 가 대장에서 그대로 넣는다.
    """
    raw = payload.get("decisions")
    if not isinstance(raw, list):
        return None, None, {}, []

    # 인용은 **대장의 지문(120자 절단)이 아니라 원문 전체**여야 한다 — 잘린 인용은
    # 권위 노릇을 못 한다. 그래서 `manifest`(원문 보유)를 쓴다.
    manifest_by_uid = {r["uid"]: r for r in manifest}
    human_uids = transcript_mod.human_utterance_uids(manifest)
    by_uid = manifest_by_uid
    user_rows, chair_rows, problems = [], [], []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        entry = dict(entry)
        entry["id"] = detail.normalize_decision_id(
            str(entry.get("id") or ""), project, topic)
        uids = [str(u).strip() for u in (entry.get("source") or []) if str(u).strip()]
        entry["source"] = uids
        # 관계 대상도 완전형으로. 축약(`D1`)을 허용해놓고 검사만 완전형을 요구하면
        # 어댑터가 허용된 표기를 썼다는 이유로 거부된다.
        entry["relations"] = [
            {**r, "target": detail.normalize_decision_id(
                str(r.get("target") or ""), project, topic)}
            for r in (entry.get("relations") or []) if isinstance(r, dict)]
        for uid in uids:
            if uid not in human_uids:
                # **두 원인을 가른다.** 「대장에 없는 UID(오타)」와 「대장에 있지만
                # 사람이 친 발화가 아님」은 고치는 방법이 정반대다 — 앞은 번호를
                # 바로잡고, 뒤는 그 발화를 출처로 쓰겠다는 판단 자체를 접어야 한다.
                # 한 이름으로 묶으면 어댑터가 번호부터 의심해 헛돌다 강등된다(규율 7).
                # 사람이 보냈지만 텍스트가 없는 입력은 사람이 아니라고 말하지 않는다 —
                # 인용할 원문이 없을 뿐이다(R5-F1-R6).
                problems.append({
                    "code": ("decision_source_unknown" if uid not in manifest_by_uid
                             else "decision_source_textless"
                             if _textless_human(manifest_by_uid[uid])
                             else "decision_source_not_human"),
                    "uid": entry["id"], "found": uid})
        (user_rows if uids else chair_rows).append(entry)

    # 인용표: UID → 발화 원문. **모델이 옮겨 적지 않는다** — 옮겨 적다 바뀌면
    # 「원문 그대로」가 깨진 걸 아무도 모른다.
    quotes = {r["uid"]: r["text"] for r in manifest_by_uid.values()}
    return user_rows, chair_rows, quotes, problems


#: 한 발화를 **함께 출처로 쓸 수 있는** 절들(R9-H2 S1). 대장 행은 목적지를 하나만 갖는데
#: 한 발화가 결정을 정하고 규율을 걸고 다음 행동을 지목하는 일은 실물에서 났다 — 목적지가
#: 같은 절만 인용을 인정하면 나머지 절이 그 발화를 인용한 저장이 거부됐다.
_SHARED_SOURCE_SECTIONS = ("Decisions", "Standing Directives", "Exact Next Step")


def _check_decision_ledger_link(user_rows: list, ledger: list[dict],
                                section: str = "Decisions",
                                code: str = "decision_ledger_mismatch",
                                shared: tuple[str, ...] = ()) -> list[dict]:
    """**대장과 결정이 서로를 가리키는가.** 한쪽만 고치는 것을 불가능하게 만든다.

    지금까지 대장의 `note` 는 *"madi-r48f-D4 원문"* 이라고 **적혀만 있고 아무도 대조하지
    않았다.** 그래서 대장은 통과하는데 결정 본문이 반대로 쓰이는 일이 생겼다.

    **두 방향의 잣대가 다르다.** 대장이 이 절로 처분했으면 이 절이 인용해야 한다 — 그대로다.
    이 절이 인용했으면 대장 처분이 `shared` 의 한 절이면 된다. 처분된 그 절이 정말
    인용했는지는 그 절의 호출이 앞 방향으로 잰다 — 그래서 `shared` 에는 **이 저장에서 인용
    대조가 실제로 도는 출처 절만** 넣는다. 비우면 같은 절만 받는다. 처분이 없거나 그 밖의
    절이면 여전히 거부한다.
    """
    placed = {r["uid"] for r in ledger if r["section"] == section}
    cited = {u for e in user_rows for u in e["source"]}
    accepted = shared if section in shared else (section,)
    disposed = {r["uid"]: r["section"] for r in ledger}
    problems = []
    for uid in sorted(placed - cited):
        problems.append({"code": code, "uid": uid,
                         "found": f"대장은 {section} 로 처분했는데 인용한 항목이 없다"})
    for uid in sorted(u for u in cited if disposed.get(u) not in accepted):
        problems.append({"code": code, "uid": uid,
                         "found": f"항목이 인용했는데 대장 처분이 {' · '.join(accepted)} 중 "
                                  f"어디도 아니다(대장: {disposed.get(uid) or '처분 없음'})"})
    return problems


def _split_standing(payload: dict, project: str, topic: str,
                    manifest: list[dict]):
    """구조화 상시 규율 배열 → (렌더용 행, 위반). Decisions 파이프(D-8)의 재사용이다.

    상시 규율은 **사용자가 건 것만** 성립한다 — `source` UID 가 없으면 chair 가 스스로
    규율을 만든 것이므로 위반이다(결정과 달리 「미승인 상시 규율」이라는 개념 자체가 모순:
    다음 세션을 구속하는 힘이 사용자 발화에서 나온다).
    """
    raw = payload.get("standing")
    if not isinstance(raw, list):
        return None, []
    human_uids = transcript_mod.human_utterance_uids(manifest)
    rows, problems = [], []
    seen_ids: set[str] = set()
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        entry = dict(entry)
        entry["id"] = detail.normalize_decision_id(
            str(entry.get("id") or ""), project, topic)
        uids = [str(u).strip() for u in (entry.get("source") or []) if str(u).strip()]
        entry["source"] = uids
        entry["relations"] = [
            {**r, "target": detail.normalize_decision_id(
                str(r.get("target") or ""), project, topic)}
            for r in (entry.get("relations") or []) if isinstance(r, dict)]
        if not uids:
            problems.append({"code": "standing_source_missing", "uid": entry["id"],
                             "found": "상시 규율에 사용자 발화 출처가 없다"})
        for uid in uids:
            if uid not in human_uids:
                # **결정과 다른 코드를 쓴다.** 규율의 미확인 출처는 오염 집합에 들어가
                # 승계·주입을 막아야 하는데, `decision_source_unknown` 을 쓰면 그 판정에
                # 안 걸려 출처가 존재하지 않는 규율이 다음 세션의 지시로 나갔다(외부 리뷰).
                # 결정과 같은 이유로 **두 원인을 가르되**, 새 코드도 오염으로 센다.
                row = next((r for r in manifest if r["uid"] == uid), None)
                problems.append({"code": ("standing_source_unknown" if row is None
                                          else "standing_source_textless"
                                          if _textless_human(row)
                                          else "standing_source_not_human"),
                                 "uid": entry["id"], "found": uid})
        # ID 는 승계·폐기가 겨누는 **유일한 손잡이**다. 형식이 어긋나거나 겹치면 어느
        # 항목을 죽이라는 것인지 정해지지 않는다 — 저장 전에 막는다.
        if not re.fullmatch(r"\S+-S\d+", entry["id"]):
            problems.append({"code": "standing_id_malformed", "uid": entry["id"],
                             "found": "상시 규율 ID 는 -S<번호> 로 끝나야 한다"})
        elif entry["id"] in seen_ids:
            problems.append({"code": "standing_id_duplicate", "uid": entry["id"],
                             "found": "같은 payload 안에 같은 ID 가 둘"})
        seen_ids.add(entry["id"])
        rows.append(entry)
    return rows, problems


def _split_rendered_items(block: str) -> list[tuple[str, str]]:
    """렌더된 절에서 최상위 목록 항목을 (id, 항목 전문) 으로 쪼갠다. 승계용."""
    items: list[tuple[str, str]] = []
    current_id, current_lines = None, []
    for line in (block or "").splitlines():
        if line.startswith("- **"):
            if current_id is not None:
                items.append((current_id, "\n".join(current_lines)))
            match = detail._DECISION_ID_RE.match(line)
            current_id = match.group(1) if match else ""
            current_lines = [line]
        elif current_id is not None:
            current_lines.append(line)
    if current_id is not None:
        items.append((current_id, "\n".join(current_lines)))
    return items


#: 「이 본문의 상시 규율을 믿을 수 없다」를 뜻하는 위반들. **승계 실패 표식은 넣지 않는다** —
#: `standing_carry_*` 는 이 본문의 규율이 나쁘다는 게 아니라 *직전* 본문을 못 읽었다는 기록이다.
#: 접두 문자열(`"standing_" in ...`)로 판정했더니 그 표식이 자기 자신을 다시 트리거해
#: **한 번 강등되면 이후 모든 저장이 영원히 막혔다**(실측 4판까지). 집합으로 못박는다.
_STANDING_TAINT_CODES = frozenset({
    "standing_source_missing",
    "standing_source_unknown",
    "standing_source_not_human",
    "standing_source_textless",
    "standing_id_malformed",
    "standing_id_duplicate",
    "standing_ledger_mismatch",
})


def _standing_demoted(front: dict) -> bool:
    """직전 저장본의 **상시 규율 자체가** 강등 사유였나.

    강등 전체를 배척하지 않는다 — 무관한 이유(교훈 형식 등)로 강등된 저장본의 규율까지
    버리면 정상 규율이 사라진다.
    """
    if str(front.get("schema_demoted", "")).strip().lower() != "true":
        return False
    recorded = {entry.split(":", 1)[0].strip()
                for entry in str(front.get("schema_problems") or "").split(",")}
    return bool(recorded & _STANDING_TAINT_CODES)


def _inspect_prev_standing(tdir, prev: str | None) -> tuple[dict | None, list[tuple[str, str]], list[dict]]:
    """직전 저장본의 frontmatter 와 `Standing Directives` 항목 목록을 한 번에 읽는다."""
    if not prev:
        return None, [], []
    prev_path = tdir / prev
    try:
        prev_body = prev_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        # 디코딩 실패도 **읽기 실패다.** `OSError` 만 잡으면 깨진 바이트를 만난 저장이
        # 승계 실패 결과 대신 `cmd_save` 전체를 예외로 끝낸다(외부 리뷰 지적).
        return None, [], [{"code": "standing_carry_failed", "uid": prev,
                           "found": "직전 본문을 읽지 못해 상시 규율 승계를 보증할 수 없다"}]
    front, _ = detail.parse_frontmatter(prev_body)
    block = detail.extract_section_block(prev_body, "Standing Directives")
    return front, _split_rendered_items(block), []


def _carry_standing_from_items(prev: str | None, front: dict | None,
                               items: list[tuple[str, str]], read_problems: list[dict],
                               new_ids: set[str], killed: set[str],
                               excluded: set[str] = frozenset()) -> tuple[list[str], list[dict]]:
    """직전 저장본의 `Standing Directives` 항목을 **CLI 가 자동 승계**한다.

    빠지는 것: ⓐ 이번 저장이 같은 ID 를 다시 선언(새 판이 이긴다)
    ⓑ 이번 저장의 관계 토큰이 죽였다(REVERSES/SUPERSEDES/ABANDONS/RETRIES)
    ⓒ 사용자 발화 확인 기록과 확인 문서 대조를 통과한 승계 제외 항목.

    **직전 본문을 못 읽으면 조용히 빈 목록을 내지 않는다.** 소리 나게 막고 사용자가 판단하게 한다.
    """
    if not prev:
        return [], []
    if read_problems:
        return [], list(read_problems)
    retired = killed | set(excluded)
    if front is not None and _standing_demoted(front):
        # **복구 경로가 있어야 한다.** 오염된 항목을 이번 판이 전부 유효하게 재선언했으면
        # 승계할 것이 없으므로 막을 이유도 없다.
        leftover = [i for i, _ in items if i and i not in new_ids and i not in retired]
        if leftover:
            return [], [{"code": "standing_carry_demoted", "uid": prev,
                         "found": f"직전 저장본의 상시 규율이 강등 상태다 — "
                                  f"재선언해야 승계된다: {', '.join(leftover)}"}]
        return [], []
    carried = [text for item_id, text in items
               if item_id and item_id not in new_ids and item_id not in retired]
    return carried, []


def _evaluate_standing_exclusions(
    raw_exclusions: object, *, root: str, project_name: str, topic: str,
    prev: str | None, prev_front: dict | None, prev_items: list[tuple[str, str]],
    prev_read_problems: list[dict], new_ids: set[str],
) -> tuple[set[str], list[dict], dict]:
    """사용자 확인 기반 상시 규율 승계 제외 요청을 검증한다.

    부적격 요청은 저장 자체를 죽이지 않고 해당 제외만 미적용 처리해 직전 규율을 보존하며,
    요청 항목별 미적용 사유를 반환한다.
    """
    if not isinstance(raw_exclusions, list):
        rej = {"index": 0, "id": None, "applied": False, "reason": "malformed_request"}
        return set(), [], {"excluded_ids": [], "applied": [], "rejected": [rej], "results": [rej]}

    id_counts: dict[str, int] = {}
    for entry in raw_exclusions:
        if isinstance(entry, dict) and isinstance(entry.get("id"), str):
            cand_id = entry["id"].strip()
            if detail.STANDING_FULL_ID_RE.fullmatch(cand_id):
                id_counts[cand_id] = id_counts.get(cand_id, 0) + 1

    prev_unavailable = bool(prev_read_problems) or (
        prev_front is not None and _standing_demoted(prev_front)
    )
    prev_ids = {item_id for item_id, _ in prev_items if item_id}
    doc_cache: dict[str, tuple[dict[str, dict] | None, str | None]] = {}

    def _load_doc(doc_raw: str) -> tuple[dict[str, dict] | None, str | None]:
        if doc_raw in doc_cache:
            return doc_cache[doc_raw]
        try:
            expanded = os.path.expanduser(doc_raw)
            candidate = Path(expanded)
            if not candidate.is_absolute():
                candidate = Path(root) / candidate
            if not candidate.is_file():
                doc_cache[doc_raw] = (None, "document_unreadable")
                return doc_cache[doc_raw]
            text = candidate.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError, ValueError):
            doc_cache[doc_raw] = (None, "document_unreadable")
            return doc_cache[doc_raw]
        doc_cache[doc_raw] = detail.parse_standing_confirmation_doc(text)
        return doc_cache[doc_raw]

    excluded_ids: set[str] = set()
    applied_records: list[dict] = []
    rejected: list[dict] = []
    results: list[dict] = []
    required_keys = ("project", "topic", "target_body", "id", "utterance", "utterance_at", "document")

    for index, entry in enumerate(raw_exclusions):
        if not isinstance(entry, dict):
            res = {"index": index, "id": None, "applied": False, "reason": "malformed_entry"}
            rejected.append(res)
            results.append(res)
            continue

        raw_id_val = entry.get("id")
        display_id = raw_id_val.strip() if isinstance(raw_id_val, str) and raw_id_val.strip() else None

        if any(not isinstance(entry.get(k), str) or not entry[k].strip() for k in required_keys):
            res = {"index": index, "id": display_id, "applied": False, "reason": "missing_field"}
            rejected.append(res)
            results.append(res)
            continue

        req_project = entry["project"].strip()
        req_topic = entry["topic"].strip()
        req_target_raw = entry["target_body"].strip()
        req_id = entry["id"].strip()
        req_utterance = entry["utterance"].replace("\r\n", "\n")
        req_utterance_at = entry["utterance_at"].strip()
        req_document = detail.sanitize_line(entry["document"].strip())
        req_session_raw = entry.get("session_id")
        if req_session_raw is not None and not isinstance(req_session_raw, str):
            res = {"index": index, "id": req_id, "applied": False, "reason": "malformed_entry"}
            rejected.append(res)
            results.append(res)
            continue
        req_session = detail.sanitize_line(req_session_raw) if req_session_raw else ""

        def _reject(reason: str) -> None:
            item = {"index": index, "id": req_id, "applied": False, "reason": reason}
            rejected.append(item)
            results.append(item)

        if not detail.CONFIRMATION_TS_RE.fullmatch(req_utterance_at):
            _reject("ambiguous_timestamp")
            continue
        if not detail.STANDING_FULL_ID_RE.fullmatch(req_id):
            _reject("ambiguous_id")
            continue
        if id_counts.get(req_id, 0) > 1:
            _reject("duplicate_id")
            continue
        if req_project != project_name:
            _reject("project_mismatch")
            continue
        if req_topic != topic:
            _reject("topic_mismatch")
            continue

        norm_target, target_err = detail.normalize_target_body(req_target_raw, topic)
        if target_err or not prev or norm_target != prev:
            _reject("target_body_mismatch")
            continue
        if prev_unavailable:
            _reject("carry_unavailable")
            continue
        if req_id not in prev_ids:
            _reject("unknown_id")
            continue
        if (req_id in new_ids
                or detail.fold_legacy_decision_id(req_id, project_name, topic) in new_ids):
            _reject("redeclared_in_save")
            continue

        doc_items, doc_err = _load_doc(entry["document"].strip())
        if doc_err:
            _reject(doc_err)
            continue
        assert doc_items is not None
        doc_rec = doc_items.get(req_id)
        if doc_rec is None:
            _reject("not_in_confirmation_document")
            continue
        if doc_rec["decision"] == "ambiguous":
            _reject("ambiguous_confirmation")
            continue
        if doc_rec["decision"] != "exclude":
            _reject("not_confirmed_for_exclusion")
            continue

        doc_norm_target, doc_target_err = detail.normalize_target_body(
            doc_rec["target_body"], doc_rec["topic"]
        )
        session_conflict = bool(
            req_session and doc_rec["session_id"] and req_session != doc_rec["session_id"]
        )
        if (doc_target_err
                or doc_rec["project"] != project_name
                or doc_rec["topic"] != topic
                or doc_norm_target != prev
                or doc_rec["utterance"] != req_utterance
                or doc_rec["utterance_at"] != req_utterance_at
                or session_conflict):
            _reject("document_mismatch")
            continue

        record = {
            "project": project_name,
            "topic": topic,
            "target_body": prev,
            "id": req_id,
            "utterance": req_utterance,
            "utterance_at": req_utterance_at,
            "document": req_document,
        }
        effective_session = req_session or doc_rec["session_id"]
        if effective_session:
            record["session_id"] = effective_session

        excluded_ids.add(req_id)
        applied_records.append(record)
        results.append({"index": index, "id": req_id, "applied": True, "reason": "applied"})

    summary = {
        "excluded_ids": [r["id"] for r in applied_records],
        "applied": applied_records,
        "rejected": rejected,
        "results": results,
    }
    return excluded_ids, applied_records, summary


def _check_decisions(sections: dict, project: str, topic: str,
                     known_ids: set[str]) -> list[dict]:
    """P-05·P-06 — 관계 토큰이 닫힌 집합인가, 참조한 ID 가 실존하는가.

    **이 검사가 저장 경로에 안 물려 있었다.** 파서 수준에서만 확인하고 `cmd_save` 에
    연결하지 않아, 닫힌 집합 밖 토큰은 오류가 아니라 `relations: []` 로 **조용히 사라졌고**
    없는 ID 참조도 그대로 저장됐다(외부 리뷰가 재현).
    """
    problems: list[dict] = []
    seen = set(known_ids)
    parsed = []
    for key in ("decisions", "unapproved", "standing"):
        block = sections.get(key) or ""
        for item in detail.parse_decisions(block):
            parsed.append((key, item))
            seen.add(item["id"])

    for key, item in parsed:
        # P-06: 완전형인가. 축약(`D1`)은 CLI 가 정규화하므로 여기 오면 이미 완전형이다.
        if not detail.is_full_decision_id(item["id"]):
            problems.append({"code": "decision_id_not_normalized", "uid": item["id"],
                             "found": key})
        for rel in item["relations"]:
            target = rel["target"]
            if target in seen:
                continue
            # 형태가 ID 가 아니면 프로젝트와 무관하게 거부한다 — 이건 확인이 아니라 문법이다.
            if not detail.is_full_decision_id(target):
                problems.append({"code": "relation_target_malformed", "uid": item["id"],
                                 "found": f"{rel['token']}: {target}"})
                continue
            # **다른 프로젝트 ID 는 거부하지 않는다** — 경험이 프로젝트를 넘어 흐르는 것이
            # ID 에 프로젝트를 넣은 이유인데, 여기서 막으면 그 인용이 통째로 불가능해진다.
            # 이 프로젝트 소속인데 없는 것만 거부한다(확인할 수 있는 범위).
            if target.startswith(f"{project}-"):
                problems.append({"code": "relation_target_missing", "uid": item["id"],
                                 "found": f"{rel['token']}: {target}"})

    # 닫힌 집합 밖 토큰: 파서가 관계로 안 잡으므로 **원문에서** 따로 센다.
    for key in ("decisions", "unapproved", "standing"):
        for token in re.findall(r"\b([A-Z]{4,})\s*[:：]\s*[A-Za-z0-9_.\-]+",
                                sections.get(key) or ""):
            if token not in detail.RELATION_TOKENS:
                problems.append({"code": "relation_token_unknown", "uid": key,
                                 "found": token})
    return problems


def _check_slotted_block(sections: dict, key: str, slots: tuple,
                         head_code: str, slot_code: str) -> tuple[list[dict], list[str]]:
    """`### <ID> — 제목` + 칸 목록 형식을 검사한다. `Lessons`·`Incidents` 공용.

    **같은 기계를 공유한다.** 사고 대장을 넣으면서 검사를 새로 쓰면 조항이 둘이 되고,
    한쪽만 고치는 사고가 생긴다 — 이 프로젝트가 이미 겪은 형태다(표 전용 검사가 목록에서
    안 돌던 일). 항목 본문 목록도 함께 돌려주어 호출자가 값 검사를 얹을 수 있게 한다.
    """
    block = (sections.get(key) or "").strip()
    if not block or _is_placeholder(block, f"{key}_default"):
        return [], []
    heads = list(_LESSON_HEAD_RE.finditer(block))
    if not heads:
        return [{"code": head_code, "uid": "", "found": "### <ID> — 제목"}], []
    problems: list[dict] = []
    bodies: list[str] = []
    for i, head in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else len(block)
        body = block[head.start():end]
        bodies.append(body)
        missing = [s for s in slots if f"**{s}**" not in body]
        if missing:
            problems.append({"code": slot_code, "uid": head.group(1),
                             "found": ", ".join(missing)})
    return problems, bodies


def _check_lessons(sections: dict) -> list[dict]:
    """P-08 — 교훈은 다섯 칸을 다 채운다. **0건은 통과**(배운 게 없는 세션이 정상이다)."""
    problems, _ = _check_slotted_block(sections, "lessons", _LESSON_SLOTS,
                                       "lesson_head_missing", "lesson_slot_missing")
    return problems


def _check_incidents(sections: dict) -> list[dict]:
    """사고는 다섯 칸을 다 채우고 **「잡은 것」은 닫힌 집합**이어야 한다 (기획 §7-bis).

    닫힌 집합인 이유는 관계 토큰과 같다 — 자유 서술이면 셀 수 없고, 세지 못하면
    「검증 절차가 실제로 무엇을 잡나」에 답할 수 없다. 그 분포가 이 대장의 존재 이유다.

    **0건도 통과시킨다.** 「사고 없음」이 거짓일 가능성은 게이트가 아니라 절 문구가
    경고한다(`0건은 의심 신호다`) — 개수를 강제하면 지어내게 된다.
    """
    problems, bodies = _check_slotted_block(sections, "incidents", _INCIDENT_SLOTS,
                                            "incident_head_missing",
                                            "incident_slot_missing")
    for body in bodies:
        match = _INCIDENT_CATCHER_RE.search(body)
        if match and match.group(1).strip() not in detail.INCIDENT_CATCHERS:
            head = _LESSON_HEAD_RE.search(body)
            problems.append({"code": "incident_catcher_unknown",
                             "uid": head.group(1) if head else "",
                             "found": match.group(1).strip()})
    return problems


def _check_incident_relations(sections: dict, project: str,
                              known_ids: set[str]) -> list[dict]:
    """사고의 관계는 **유효한 사고 헤딩**에서만 생산해 검사한다.

    사고 본문은 다섯 칸의 산문이라 절 전체 정규식으로 훑으면 `NOTE:` 같은 정상 설명을
    관계 토큰으로 오인한다. 반대로 목록형 가짜 ID를 `seen`에 넣으면 없는 대상도 실재처럼
    보인다. 관계는 표준 `### <ID> … (TOKEN: target)` 헤딩의 첫 항목에서만 읽고, 대상은
    실제 사고 헤딩과 기존 색인으로만 확인한다.
    """
    items = detail.parse_incident_records(sections.get("incidents") or "")
    problems: list[dict] = []
    seen = set(known_ids) | {item["id"] for item in items}
    for item in items:
        for rel in item["relations"]:
            target = rel["target"]
            if target in seen:
                continue
            if not detail.is_full_decision_id(target):
                problems.append({"code": "relation_target_malformed", "uid": item["id"],
                                 "found": f"{rel['token']}: {target}"})
            elif target.startswith(f"{project}-"):
                problems.append({"code": "relation_target_missing", "uid": item["id"],
                                 "found": f"{rel['token']}: {target}"})

        for token in item["_unknown_relation_tokens"]:
            problems.append({"code": "relation_token_unknown", "uid": item["id"],
                             "found": token})
    return problems


def _density_line(ledger: list[dict], lang: str) -> str:
    """`없음` 비율을 CLI 가 계산해 박는다. 직전 `유지` 비율 69% 가 비교 기준이다."""
    total = len(ledger)
    none_count = sum(1 for r in ledger if r["section"] == detail.LEDGER_NONE)
    placed = sum(1 for r in ledger
                 if r["section"] and r["section"] != detail.LEDGER_NONE)
    pct = round(none_count * 100 / total) if total else 0
    return messages.msg("ledger_density", lang, total=total, placed=placed,
                        none_count=none_count, none_pct=pct)


_ACTIVE_CONSTRAINTS = "ACTIVE-CONSTRAINTS.md"


def _active_constraints_path(root: str) -> Path:
    return Path(root) / ".handoff" / _ACTIVE_CONSTRAINTS


#: 선언 줄(R16-H3 T2) — 줄 전체가 `<!-- handoff:<이름> … -->` 인 줄. 이름에 콜론이 든 관리 표지
#: (`handoff:session-rules:begin`)·일반 주석·다른 글 속에 인용된 선언은 선언 줄이 아니다.
_DECL_LINE_RE = re.compile(r"^<!--\s*handoff:[a-z][a-z-]*\s[^\r\n]*-->\s*$")
#: 낙서장 표지(T1). 선언 줄이어야 한다 — 글 속에 인용된 표지는 켜지 않는다.
_SCRATCHPAD_DECL_RE = re.compile(r'^<!--\s*handoff:scratchpad\s+topics="([^"\r\n]*)"\s*-->\s*$')
#: 안내 선언(T2)의 이름. 안내도 선언 줄이라 저장 언어가 바뀌어도 낙서로 읽히지 않는다.
_SCRATCHPAD_NOTE_RE = re.compile(r"^<!--\s*handoff:scratchpad-note\s")
_SCRATCHPAD_ARCHIVE = "scratchpad-archive"


def _decl_lines(text: str) -> list[str]:
    return [line.rstrip("\r") for line in (text or "").split("\n")
            if _DECL_LINE_RE.match(line.rstrip("\r"))]


def _scratchpad_topics(text: str | None) -> list[str] | None:
    """켠 프로젝트면 표지의 토픽 목록, 표지가 없으면 `None`(R16-H3 T1). 표지가 여럿이면 합친다."""
    found: list[str] | None = None
    for line in _decl_lines(text or ""):
        match = _SCRATCHPAD_DECL_RE.match(line)
        if match:
            found = (found or []) + [t for t in re.split(r"[\s,]+", match.group(1).strip()) if t]
    return found


def _scratchpad_scribbled(text: str) -> bool:
    """빈 줄도 선언 줄도 아닌 줄이 하나라도 있나(T2 「낙서」)."""
    return any(line.strip() and not _DECL_LINE_RE.match(line.rstrip("\r"))
               for line in (text or "").split("\n"))


def _scratchpad_fresh(text: str, lang: str) -> str:
    """비운 뒤의 새 낙서장 — 안내 선언 하나 + 원래 선언 줄(원래 순서, 옛 안내는 뺀다)."""
    kept = [line for line in _decl_lines(text) if not _SCRATCHPAD_NOTE_RE.match(line)]
    return "\n".join([messages.msg("scratchpad_note_line", lang), *kept]) + "\n"


def _scratchpad_archive_path(root: str, now, writer_session) -> Path:
    """`.handoff/scratchpad-archive/ACTIVE-CONSTRAINTS-<시각>-<세션>.md`(T4)."""
    raw = "" if writer_session in (None, "null") else str(writer_session)
    session = re.sub(r"[^A-Za-z0-9-]", "", raw[:8]) or "unknown"
    return (Path(root) / ".handoff" / _SCRATCHPAD_ARCHIVE
            / f"ACTIVE-CONSTRAINTS-{now.strftime('%Y-%m-%d-%H%M%S')}-{session}.md")


def _rotate_scratchpad(path: Path, archive: Path, lang: str) -> tuple[str | None, list[str]]:
    """보관 먼저, 그다음 새 파일(T5). 보관에는 **쓰는 시점의 원문**을 옮긴다. 지우지 않는다.

    `(보관 경로 또는 None, 경고)`. 보관이 실패하면 원본을 건드리지 않는다.
    """
    try:
        raw = path.read_bytes()
        archive.parent.mkdir(parents=True, exist_ok=True)
        with open(archive, "xb") as handle:   # 덮지 않는다 — 있으면 FileExistsError.
            handle.write(raw)
    except (OSError, UnicodeError) as exc:
        return None, [messages.msg("warn_scratchpad_archive_failed", lang,
                                   reason=f"{type(exc).__name__}: {exc}")]
    try:
        atomicio.atomic_write_text(str(path), _scratchpad_fresh(raw.decode("utf-8"), lang))
    except (OSError, UnicodeError) as exc:
        return str(archive), [messages.msg("warn_scratchpad_reset_failed", lang,
                                           reason=f"{type(exc).__name__}: {exc}")]
    return str(archive), []


def _read_constraints(root: str) -> str | None:
    """`ACTIVE-CONSTRAINTS.md` 원문. 없거나 못 읽으면 `None` — 낙서장 판정은 그때 꺼진 것으로 본다."""
    try:
        return _active_constraints_path(root).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None


def _active_constraints_skeleton(project_name: str, lang: str) -> str:
    """프로젝트 전역 제약의 단일 append-only 목록 골격."""
    return messages.msg("active_constraints_skeleton", lang, project_name=project_name)


def _ensure_active_constraints(root: str, project_name: str, lang: str) -> Path:
    """파일이 없을 때만 만든다. 기존 파일은 어떤 절도 재생성하지 않는다."""
    path = _active_constraints_path(root)
    if not path.exists():
        atomicio.atomic_write_text(str(path), _active_constraints_skeleton(project_name, lang))
    return path


def _active_constraint_entries(entries: object, body: str) -> tuple[list[dict], bool]:
    """기존 handoff 산출물을 현행 제약으로 **명시적으로** 승격한 항목만 받는다.

    ``text``와 ``source``는 이미 조립된 본문에 실제로 있어야 한다. CLI는 제약 문장을
    새로 만들거나 Incident/RETRIES를 자동 승격하지 않는다. ``source``는 기존 UID/ID이고
    append 중복 방지에만 쓴다.

    ``scope`` 는 기본이 **등재한 토픽**이다(R14-H1 S1). 사용자가 프로젝트 전역으로 지정한
    항목만 ``"global"`` 로 온다. 그 밖의 값은 지어낸 범위라 목록 전체를 거부한다.
    """
    if entries is None:
        return [], True
    if not isinstance(entries, list):
        return [], False
    out: list[dict] = []
    for entry in entries:
        if not isinstance(entry, dict):
            return [], False
        text = detail.sanitize_line(entry.get("text"))
        source = detail.sanitize_line(entry.get("source")).replace("`", "")
        document = detail.sanitize_line(entry.get("document")).replace("`", "")
        if not text or not source or text not in body or source not in body:
            return [], False
        scope = entry.get("scope")
        if scope in (None, "", "topic"):
            scope = "topic"
        elif scope != "global":
            return [], False
        out.append({"text": text, "source": source, "document": document, "scope": scope})
    return out, True


#: 등재 항목의 범위 표식(R14-H1 S1). 저장이 `출처:` 줄에 붙이고 재개가 읽는다.
#: 표식이 없는 줄은 이 표식 전에 등재된 항목이다 — 그때의 계약은 「사용자가 전역 제약에
#: 추가하라고 명시한 경우에만」 등재였으므로 **전역**으로 읽는다. 숨기면 사용자가 건 제약이
#: 다른 토픽 재개에서 조용히 사라진다.
_SOURCE_LINE_RE = re.compile(r"^  - 출처: `([^`\r\n]*)`")
_SCOPE_TOPIC_RE = re.compile(r" · 범위: 토픽 `([^`\r\n]+)`")
#: 출처 줄의 저장본 포인터(`.handoff/<토픽>/<파일>`)에서 등재한 토픽을 읽는다.
_ORIGIN_TOPIC_RE = re.compile(r"^  - 출처: `[^`\r\n]*` · `\.handoff/([^/`\r\n]+)/")


def _entry_scope_key(source_line: str) -> str:
    """`출처:` 줄의 범위 열쇠 — ``topic:<토픽>`` 또는 ``global``."""
    match = _SCOPE_TOPIC_RE.search(source_line)
    return f"topic:{match.group(1)}" if match else "global"


def _append_active_constraints(path: Path, entries: list[dict],
                               handoff_pointer: str, topic: str) -> bool:
    """단일 Markdown 목록 끝에만 기존 handoff 원문을 append한다.

    기존 파일의 문장·주석·개행을 다시 렌더하거나 해석하지 않는다. 같은 토픽에서 등재한 같은
    source·같은 범위는 같은 저장을 다시 append하지 않게 하는 좁은 기계 경계다. **등재 토픽과
    범위를 열쇠에 넣는다** — UID 는 세션 지역 번호라 다른 토픽의 `U0001` 과 겹치고, source
    만으로 막으면 다른 토픽이 지정한 항목(전역 포함)이 등재되지 않는다(R14-H1 S1).
    """
    if not entries:
        return True
    try:
        raw = path.read_bytes()
        existing = raw.decode("utf-8")
    except (OSError, UnicodeError):
        return False
    additions: list[str] = []
    topic_mark = topic.replace("`", "")
    seen = set()
    for line in existing.splitlines():
        match = _SOURCE_LINE_RE.match(line)
        if match:
            origin = _ORIGIN_TOPIC_RE.match(line)
            seen.add((match.group(1), _entry_scope_key(line),
                      origin.group(1).replace("`", "") if origin else None))
    for entry in entries:
        global_scope = entry.get("scope") == "global"
        key = (entry["source"], "global" if global_scope else f"topic:{topic_mark}",
               topic_mark)
        if key in seen:
            continue
        seen.add(key)
        scope_mark = "범위: 전역" if global_scope else f"범위: 토픽 `{topic_mark}`"
        line = (f"- {entry['text']}\n  - 출처: `{entry['source']}` · `{handoff_pointer}`"
                f" · {scope_mark}")
        if entry["document"]:
            line += f" · 문서: `{entry['document']}`"
        additions.append(line)
    if not additions:
        return True
    newline = b"" if not raw or raw.endswith((b"\n", b"\r")) else b"\n"
    updated = raw + newline + ("\n\n".join(additions) + "\n").encode("utf-8")
    atomicio.atomic_write_bytes(str(path), updated)
    return True


def _frontmatter_list(values: object) -> list[str]:
    """frontmatter JSON 배열로 남길 구조 입력. 새 산문 파서는 만들지 않는다."""
    if not isinstance(values, list):
        return []
    return [detail.sanitize_line(value) for value in values if detail.sanitize_line(value)]


def cmd_save(payload: dict, cwd: str, global_root: str | None = None) -> dict:
    """상세 정본 저장 → 글로벌 CURRENT.md best-effort 재생성."""
    warnings: list[str] = []
    lang = messages.resolve_lang(payload.get("lang"))

    root = repo.resolve_root(cwd, payload.get("root"))
    name = repo.project_name(root)
    topic = topics.normalize_topic(payload["topic"])
    source = _validate_source(payload.get("source"), warnings, lang)
    global_root = global_root or _default_global_root(source)
    summary = (payload.get("summary") or "").strip() or topic
    status_val = _normalize_save_status(payload.get("status"))
    if not (payload.get("summary") or "").strip():
        warnings.append(messages.msg("warn_summary_missing", lang))

    project_id = repo.ensure_project_id(root)
    if repo.project_id_uncommitted(root):
        warnings.append(messages.msg("warn_project_id_uncommitted", lang))

    # 세션 값은 **한 번 정해** 전사 찾기와 `writer_session` 이 같이 쓴다(R9-H2 S2).
    # 둘이 따로 정하면 대장은 한 세션에서 나오고 저장본은 다른 세션을 적는다.
    fmt = _transcript_format(payload)
    session, overridden = _session_axis(payload.get("session_id"), fmt, source)
    if overridden:
        warnings.append(_session_warning(session, overridden, lang, fmt))

    # **여기서 한 번 구해 아래 소비자 넷이 나눠 쓴다** — 대장 · 저작 모델 ·
    # 손상 줄 계수 · 대화 꼬리. 각자 구하면 체인 탐색이 네 번 돌고, 무엇보다
    # 넷이 서로 다른 범위를 볼 수 있다.
    transcripts, transcript_gaps = _save_transcripts(payload, cwd, session)
    warnings.extend(
        messages.msg(_CHAIN_GAP_MESSAGES.get(gap.get("reason"),
                                             "warn_compact_chain_incomplete"),
                     lang, after=gap["after"],
                     logical_parent=gap["logical_parent"],
                     session_id=gap.get("session") or "",
                     tried=" | ".join(gap.get("tried") or []) or "-")
        for gap in transcript_gaps)

    git = repo.git_meta(root)
    now = repo.now_local()
    created_iso = repo.iso8601(now)
    created_human = now.strftime("%Y-%m-%d %H:%M")

    tdir = detail.topic_dir(root, topic)
    prev = detail.read_latest_target(tdir)
    latest_path = tdir / "LATEST.md"
    snapshot = latest_path.read_bytes() if latest_path.exists() else None

    orphan = detail.detect_orphan(tdir, prev, lang)
    if orphan:
        warnings.append(orphan)

    cross_project = _cross_project_files(root, payload.get("files_touched", []))
    if cross_project:
        examples = cross_project[:5]
        warnings.append(messages.msg(
            "warn_cross_project_files", lang,
            count=len(cross_project), paths=", ".join(examples),
        ))

    meta = {
        "topic": topic,
        "created": created_iso,
        "project_root": root,
        "status": status_val,
        "prev": prev,
        "source": source,
        # 저장 언어를 기록한다. resume 이 지시문을 재개 시점에 생성하므로(R7), 이게 없으면
        # 재개 머신의 env/OS 로케일이 언어를 다시 정해 **저장 언어와 갈린다** — en 으로 저장한
        # 핸드오프를 한국어 환경에서 재개하면 프롬프트는 영어인데 지시는 한국어가 됐다(실측).
        "lang": lang,
        # 저작 조건(R8). **payload 가 정본, env 는 폴백이다** — 코어가 특정 호스트의
        # 변수 이름을 알면 벤더가 늘 때마다 코어가 바뀐다. 어댑터가 자기 호스트 값을
        # 이 이름으로 번역해 넘기고, 코어는 이 이름만 안다(승인 5: 표면층이 걸러서 넘긴다).
        # **실측이 정본, 신고가 폴백이다.** 순서를 뒤집으면 안 된다 — E4 에서 신고값
        # `claude-opus-5` 가 실제 저작자 `claude-sonnet-5` 와 달랐다(트랜스크립트 실측).
        "writer_model": (_measured_writer_model(transcripts, payload)
                         or payload.get("writer_model") or payload.get("model")),
        "writer_effort": payload.get("writer_effort") or os.environ.get("HANDOFF_EFFORT"),
        # **세션만은 예외다(R9-H2 S2)** — 번역을 어댑터에 맡겼더니 다른 축의 값이 두 번
        # 넘어왔다. 대장을 찾은 것과 같은 값(`_session_axis`)을 적는다. 그 값이 없을 때만
        # 옛 폴백으로 간다.
        "writer_session": session or os.environ.get("HANDOFF_SESSION_ID"),
        # 조직이 이 작업을 부르는 이름(라운드·티켓·에픽). **저장하는 세션이 적는다** —
        # 그 세션은 사용자와 대화하며 확정한 값을 들고 있다. 재개는 이 값을 새로
        # 판단하지 않고 실린 것을 옮기기만 한다.
        #
        # **토픽에서 유추하지 않는다.** 토픽은 파일 축이고 한 작업이 여러 토픽에
        # 흩어진다 — 실측으로 한 라운드가 토픽 셋, 다른 라운드는 열여덟 개였고
        # 작업이 아닌 토픽도 섞여 있었다. 유추하면 틀린 값이 매 기록에 박힌다.
        # `sanitize_line` 이지 `sanitize_frontmatter_value` 가 아니다. 후자는 `code:uid,
        # code:uid` 로 직렬화되는 `schema_problems` 용이라 `:`·`,` 를 지우는데, 이 파서는
        # **첫 콜론만** 나누므로(`detail.parse_frontmatter`) 값 안의 콜론은 무해하다.
        # 지우면 `R48f:H1` 이 `R48f H1` 이 되어 「그대로 실어 나른다」가 깨진다.
        "work_id": detail.sanitize_line(payload.get("work_id") or "") or None,
        "covers_from": payload.get("covers_from"),
        "summary": summary,
        "git": git,
    }
    sections = _normalize_sections(payload.get("sections", {}), warnings, lang)

    # ── 스키마 게이트 (R8) ──────────────────────────────────────────────
    # **디스크에 쓰기 전에** 판정한다. 거부된 payload 가 LATEST 를 이미 건드린 뒤면
    # 재시도·강등 경로 전체가 오염된다.
    #
    # 흐름: 위반 → 거부(ok=false) → 어댑터가 해당 항목만 쪼개 **1회** 재제출 →
    #       그래도 위반이면 `force_schema: true` 로 **강등 저장**(위반이 frontmatter 에 박힌다).
    #
    # 재시도가 1회인 이유: 검사가 위반을 **한꺼번에 전부** 돌려주므로 한 번에 다 고칠 수 있다.
    # 1회가 실패했다면 같은 루프의 2회가 다르게 나올 근거가 없고, 80~95% 컨텍스트에서
    # 전 절 재발화는 회당 수천~수만 토큰이라 창만 태운다.
    # P-06: 축약 ID 를 완전형으로. **검사보다 먼저** 한다 — 정규화 전에 검사하면
    # 어댑터가 허용된 축약을 썼다는 이유로 거부된다.
    for key in ("decisions", "unapproved", "lessons", "incidents"):
        if sections.get(key):
            sections[key] = detail.normalize_decision_ids_in_block(
                sections[key], name, topic)

    reading = _save_reading(transcripts, payload)
    manifest = reading["rows"]
    ledger = _merge_ledger(manifest, payload.get("utterance_ledger") or [])

    # ── 결정: 인용이 권위, 해석은 비권위 (D-8) ──────────────────────────
    # 모델은 UID 만 가리킨다. 인용문·주체·절 배치는 CLI 가 만든다.
    user_rows, chair_rows, quotes, dec_problems = _split_decisions(
        payload, name, topic, manifest)
    # 출처 절 셋 가운데 **인용 대조가 실제로 도는 절**(R9-H2 S1). 산문 결정은 인용을 셀 수
    # 없어 결정 대조가 안 돈다 — 그때 Decisions 처분을 다른 절 인용이 받아 주면 그 처분은
    # 아무도 안 잰다.
    linked = tuple(s for s in _SHARED_SOURCE_SECTIONS
                   if s != "Decisions" or user_rows is not None)
    if user_rows is not None:
        sections["decisions"] = detail.render_decisions(user_rows, quotes, lang)
        sections["unapproved"] = detail.render_decisions(chair_rows, quotes, lang)
        if manifest:
            dec_problems += _check_decision_ledger_link(user_rows, ledger, shared=linked)

    # ── 상시 규율: 인용(권위) + CLI 자동 승계 (압축의 「축자 보존」 이식) ──
    quotes_all = {r["uid"]: r["text"] for r in manifest}
    standing_rows, standing_problems = _split_standing(payload, name, topic, manifest)
    standing_rows = standing_rows or []
    # **폐기 권한은 사용자 출처가 있는 항목에만 있다.** `chair_rows` 를 넣으면 미승인
    # 제안 하나가 사용자 규율을 지울 수 있다(외부 리뷰 재현: `source: []` + `REVERSES: S1`
    # 로 사용자 규율이 사라졌다). 규율의 구속력이 사용자 발화에서 나오므로 해제도 같아야 한다.
    # 출처 UID 가 **매니페스트에 실재하는 사람 발화**여야 한다. 가짜 UID와 하네스
    # 래퍼는 대장에 남아도 `system`으로 분류돼 공용 사람 UID 집합에 들어가지 않는다.
    # 새 규율을 거는 `_split_standing`도 같은 집합을 쓴다.
    human_uids = transcript_mod.human_utterance_uids(manifest)
    authorized = [e for e in standing_rows + (user_rows or [])
                  if e.get("source") and set(e["source"]) <= human_uids]
    killed = {r["target"] for e in authorized
              for r in (e.get("relations") or [])
              if r.get("token") in detail.RELATION_KILLS}
    new_standing_ids = {e["id"] for e in standing_rows}
    prev_front, prev_items, prev_read_problems = _inspect_prev_standing(tdir, prev)
    exclusion_summary: dict | None = None
    excluded_ids: set[str] = set()
    if payload.get("standing_exclusions") is not None:
        excluded_ids, applied_exclusions, exclusion_summary = _evaluate_standing_exclusions(
            payload.get("standing_exclusions"),
            root=root, project_name=name, topic=topic,
            prev=prev, prev_front=prev_front, prev_items=prev_items,
            prev_read_problems=prev_read_problems, new_ids=new_standing_ids,
        )
        if applied_exclusions:
            meta["standing_exclusions"] = applied_exclusions
        for rej in exclusion_summary["rejected"]:
            warnings.append(messages.msg(
                "warn_standing_exclusion_rejected", lang,
                index=rej["index"], item_id=rej["id"] or "(none)", reason=rej["reason"],
            ))
    carried, carry_problems = _carry_standing_from_items(
        prev, prev_front, prev_items, prev_read_problems,
        new_standing_ids, killed, excluded_ids,
    )
    standing_problems += carry_problems
    # **어댑터가 넘긴 산문을 그대로 싣지 않는다.** 이 절은 항상 구조화 입력에서 렌더한다 —
    # `sections.standing` 에 마크다운을 직접 넣어 출처 검사(`standing_source_missing`)와
    # 대장 대조를 통째로 우회하고 resume 까지 주입되던 경로를 막는다(외부 리뷰 재현).
    # 새로 렌더하는 규율은 출처마다 원문 경계를 남긴다(R14-H1 S6 — 재개가 같은 발화를 그
    # 경계로만 가른다). 승계 항목은 직전 본문의 글 그대로다 — 옛 본문을 소급해 고치지 않는다.
    standing_parts = carried + ([detail.render_decisions(standing_rows, quotes_all, lang,
                                                         bounded=True)]
                                if standing_rows else [])
    sections["standing"] = "\n".join(standing_parts)
    if manifest:
        standing_problems += _check_decision_ledger_link(
            standing_rows, ledger, section="Standing Directives",
            code="standing_ledger_mismatch", shared=linked)
    dec_problems += standing_problems

    # 다음 행동의 근거 발화 — 지시가 원문으로 있어야 손이 바로 움직인다(5요건 ②).
    next_src = [str(u).strip() for u in (payload.get("next_step_source") or [])
                if str(u).strip()]
    # v6 writer contract: authority UID와 대상 경로는 본문 산문을 재파싱하지 않아도 되는
    # frontmatter 구조로 함께 남긴다. 경로는 저장·resume이 해석하지 않고 활성화 계층이
    # `live_changed_paths`와 대조할 수 있는 기계 사실이다.
    meta["exact_source_uids"] = _frontmatter_list(next_src)
    meta["exact_target_paths"] = _frontmatter_list(payload.get("next_step_targets"))
    meta["body_contract"] = 1
    quote_lines = []
    for uid in next_src:
        if uid not in quotes_all:
            dec_problems.append({"code": "decision_source_unknown",
                                 "uid": "exact_next_step", "found": uid})
            continue
        # **권위는 사람 발화에서만 나온다.** 결정·상시 규율은 이미 `human_uids` 로
        # 거르는데 Exact 만 `quotes_all` 만 봤다 — 하네스 레코드(`<command-name>` 같은
        # `kind: system` 줄)의 UID 를 대면 인용이 붙고 미승인 표시는 안 붙었다.
        # 사람이 시키지 않은 행동이 사용자 근거가 있는 것처럼 보였다(외부 리뷰 실측).
        if uid not in human_uids:
            row = next((r for r in manifest if r["uid"] == uid), {})
            dec_problems.append({"code": ("exact_source_textless" if _textless_human(row)
                                          else "exact_source_not_human"),
                                 "uid": "exact_next_step", "found": uid})
            continue
        # 출처마다 원문 경계를 남긴다(R14-H1 S6) — 상시 규율과 같은 표식이다.
        quote_lines.append(detail.QUOTE_MARK.format(uid=uid))
        quote_lines += [f"> {line}".rstrip() for line in quotes_all[uid].splitlines()]
    if quote_lines:
        sections["exact_next_step"] = (
            (sections.get("exact_next_step") or "").rstrip()
            + "\n\n" + "\n".join(quote_lines)).strip()
    elif (sections.get("exact_next_step") or "").strip():
        # **출처가 없으면 chair 가 정한 것이다.** 결정은 이 경우 자동으로
        # `Unapproved Proposals` 로 가고 「출처: chair(미승인)」이 박히며, 상시 규율은
        # 아예 거부된다. 그런데 Exact 만 표시 없이 통과했다 — 그래서 chair 가 스스로
        # 정한 다음 행동이 근거 원문 없이 명령형으로 실렸고, 세션이 저장 직후 그것을
        # 실행했다(2026-08-22 madi r75e 실측: 벤더 한 판이 그대로 나갔다).
        #
        # 거부하지는 않는다 — 다음 행동을 지시받지 않은 세션이 흔하고 chair 추정은
        # 쓸모가 있다. 다만 **사용자 지시로 위장되면 안 된다.** 재개는 이 절을 본문에서
        # 그대로 읽어 블록 2 에 실으므로, 여기 한 줄이 재개까지 따라간다.
        sections["exact_next_step"] = (
            messages.msg("exact_unapproved_marker", lang) + "\n\n"
            + sections["exact_next_step"].strip())
    # 결정·규율과 **같은 규칙**을 적용한다. 이게 없으면 대장은 「다음 행동으로 담았다」고
    # 하는데 정작 근거 원문이 없는 저장이 통과하고, 반대로 다른 절로 처분한 UID 를
    # 인용해도 통과했다(외부 리뷰 재현). 출처 절끼리의 공동 인용만은 받는다(R9-H2 S1 —
    # 한 발화가 결정·규율·다음 행동을 함께 맡는다).
    if manifest:
        dec_problems += _check_decision_ledger_link(
            [{"source": next_src}], ledger, section="Exact Next Step",
            code="next_step_ledger_mismatch", shared=linked)

    # ── 원칙 후보(R17): 고르는 것은 모델, 원문·앞말·번호·승계는 CLI ──
    carried = principles.read_open(tdir, prev)
    sections["principles"], meta["principle_seq"], principle_problems = principles.build(
        payload, manifest, carried, created_iso[:10], lang)
    dec_problems += principle_problems
    # 직전 저장본을 못 읽은 저장은 다른 위반처럼 거부되고 강등 저장으로 지나간다 — 후보 때문에 세션
    # 맥락을 잃지 않는다. 못 읽은 파일은 frontmatter 로 넘겨 다음 저장이 되살린다(리뷰 1 F1).
    meta["principle_unread"] = carried.starts
    if prev in carried.unread:
        dec_problems.append({"code": "principle_carry_failed", "uid": prev,
                             "found": f"열린 후보를 이어 싣지 못했다 — {carried.unread[prev]}"})
    warnings.extend(messages.msg("principle_unread", lang, path=path, reason=reason)
                    for path, reason in carried.unread.items())
    # 안 넘긴 저장을 거부하지 않는다 — 설치된 옛 어댑터의 저장이 전부 막힌다. 소리만 낸다.
    if human_uids and payload.get("principle_candidates") is None:
        warnings.append(messages.msg("warn_principles_unjudged", lang))

    schema_problems = _check_ledger(manifest, ledger, sections) if manifest else []
    schema_problems += dec_problems
    # P-05·P-06·P-08 — 기획이 정해둔 게이트 셋. **이게 안 물려 있었다**(외부 리뷰 R8-001).
    # 대장 유무와 무관하게 돈다: 세션 식별자가 없어도 결정·교훈 형식은 검사할 수 있다.
    known_ids = _known_decision_ids(root)
    schema_problems += _check_decisions(sections, name, topic, known_ids)
    schema_problems += _check_lessons(sections)
    schema_problems += _check_incidents(sections)
    schema_problems += _check_incident_relations(sections, name, known_ids)

    # 트랜스크립트에 파싱 불가능한 줄이 있으면 **대장이 불완전할 수 있다.** 그대로 두면
    # 「모든 UID 를 처분했다」가 100% 로 나와 보증이 거짓이 된다 — 소리 나게 막는다.
    # 대화 꼬리(Recent Dialogue)는 페이로드 입력이 없다 — 대장과 같은 판독 스냅샷에서
    # 전부 CLI 가 실측한다. 앞 판은 여기서 다시 읽어, 그 사이 파일이 사라지면 대장과
    # 꼬리가 서로 다른 세션을 가리켰다.
    dialogue = reading["tail"]
    # 손상 줄은 대장을 읽을 때 **같은 읽기에서** 세어졌다 — 따로 훑으면 대장이 본
    # 범위와 다른 범위를 셀 수 있고 260MB 체인을 한 번 더 읽는다(실측 0.62초).
    if reading["malformed"]:
        schema_problems.append({"code": "transcript_corrupt", "uid": "",
                                "found": f"{reading['malformed']}줄"})
    # **못 읽은 전사는 이름으로 알린다.** 조용히 물러서면 앞 구간이 빠진 대장이
    # 전수로 보고되고, 저장은 성공한 것처럼 보인다.
    for member in reading["unreadable"]:
        warnings.append(messages.msg("warn_compact_chain_unreadable", lang,
                                     after=member, logical_parent=""))
    # **찾고도 입력을 하나도 읽지 못하면 소리 낸다(R9-H2 S5).** 조용히 두면 빈 대장이 처분할
    # 것이 없는 정상 저장처럼 나간다 — Codex 가 발화 자리를 옮긴 뒤 실제로 그렇게 나갔다.
    if _no_readable_input(transcripts, reading):
        warnings.append(messages.msg("warn_no_readable_input", lang,
                                     transcript=transcripts[-1].name))

    if schema_problems and not payload.get("force_schema"):
        out = _result("save", root, name, project_id,
                      warnings + [messages.msg("warn_schema_rejected", lang,
                                               count=len(schema_problems))],
                      {"saved": False, "schema_problems": schema_problems,
                       "retry_hint": "빠진 UID 를 처분하고 목적지를 절 이름으로 고쳐 1회 "
                                     "재제출. 그래도 걸리면 force_schema: true 로 강등 저장."})
        out["ok"] = False
        return out
    if schema_problems:
        meta["schema_demoted"] = True
        # 기획 §8 — frontmatter 한 줄에 실리므로 구분자·개행을 뺀다. uid 는 어댑터가
        # 통제하는 값이라, 콤마를 심으면 **가짜 오염 코드**가 되고 개행을 심으면
        # **`schema_demoted: true` 를 덮는 새 줄**이 된다(둘 다 실측).
        meta["schema_problems"] = ", ".join(
            f"{detail.sanitize_frontmatter_value(p['code'])}:"
            f"{detail.sanitize_frontmatter_value(p.get('uid'))}"
            for p in schema_problems)
        warnings.append(messages.msg("warn_schema_demoted", lang,
                                     count=len(schema_problems)))

    # 낙서장(R16-H3 T3·T4) — **쓰기 전에** 판정한다. 켠 토픽에 낙서가 있으면 ack 없이는 아무
    # 파일도 쓰지 않고 알림만 돌려주고, 보관 이름이 이미 있으면 덮지 않고 실패한다.
    constraints_raw = _read_constraints(root)
    scratch_topics = _scratchpad_topics(constraints_raw)
    scratch_archive = None
    if (scratch_topics is not None and topic in scratch_topics
            and _scratchpad_scribbled(constraints_raw or "")):
        scratch_archive = _scratchpad_archive_path(root, now, meta.get("writer_session"))
        rel_archive = _rel(root, scratch_archive)
        if scratch_archive.exists():
            out = _result("save", root, name, project_id,
                          warnings + [messages.msg("warn_scratchpad_archive_exists", lang,
                                                   path=rel_archive)],
                          {"saved": False, "scratchpad_archive_exists": rel_archive})
            out["ok"] = False
            return out
        if payload.get("scratchpad_ack") is not True:
            notice = messages.msg("scratchpad_notice", lang, path=rel_archive)
            out = _result("save", root, name, project_id, warnings + [notice],
                          {"saved": False, "scratchpad_notice": notice})
            out["ok"] = False
            return out

    # 세션 값이 있었는데 읽은 전사가 하나도 없으면 대장이 **없는** 것이다 — 델타 구간에 새
    # 발화가 0건인 대장과 다르다. 둘을 같은 문구로 두면 재개가 정상 저장까지 불완전으로
    # 표시한다. 본문이 둘을 가르고 재개가 그것을 읽는다(R9-H2).
    ledger_unavailable = bool(session) and (
        not transcripts or len(reading["unreadable"]) >= len(transcripts))
    body = detail.assemble_body(meta, sections, payload.get("files_touched", []),
                               created_human, lang, ledger=ledger, dialogue=dialogue,
                               ledger_unavailable=ledger_unavailable)
    if manifest:
        # 밀도 줄은 **CLI 가** 계산해 대장 머리에 박는다 — 어댑터가 쓰면 자기 신고다.
        body = body.replace("## Utterance Ledger\n\n",
                            "## Utterance Ledger\n\n"
                            + _density_line(ledger, lang) + "\n\n", 1)

    existing = {p.name for p in tdir.glob("*.md")} if tdir.exists() else set()
    detail_path = None
    for _ in range(5):  # 동시 충돌 시 새 UUID 로 재시도.
        filename = detail.detail_filename(now, existing)
        try:
            detail_path = detail.write_detail(tdir, filename, body)
            break
        except FileExistsError:
            existing.add(filename)
    if detail_path is None:
        raise FileExistsError("파일명 충돌이 반복됨 — 저장 중단.")

    # 동시성: 본문 저장 사이 LATEST 가 바뀌었으면 포인터 갱신 중단 (test 10).
    #
    # **전역 제약 append 는 이 판정 뒤에 온다.** 앞에 두면 경쟁에서 진 저장본의 제약도
    # 파일에 남는데, `_chain_bodies()` 는 LATEST 에 안 이어진 그 본문을 의도적으로
    # 제외한다 — 제약만 살아남아 존재하지 않는 체인의 경로를 가리키며 모든 재개의
    # 블록 2 에 주입된다. 두 권위 경계가 어긋나는 자리였다(외부 리뷰 2026-08-21).
    current_latest = latest_path.read_bytes() if latest_path.exists() else None
    if snapshot != current_latest:
        # 충돌 메시지는 _conflict_report 의 lead 문구가 전달하므로, report 의 ⚠경고 블록엔
        # 그 외 경고(source·project-id·orphan 등)만 넣는다(중복 방지). result.warnings 에는 포함.
        pre_conflict_warnings = list(warnings)
        warnings.append(messages.msg("warn_concurrent_save", lang))
        return _result("save", root, name, project_id, warnings, {
            **({"standing_exclusions": exclusion_summary} if exclusion_summary is not None else {}),
            "topic": topic,
            "status": status_val,
            "summary": summary,
            "detail_path": _rel(root, detail_path),
            "concurrent_conflict": True,
            "latest_target_other": prev,
            "git": git,
            "report": _conflict_report(topic, name, _rel(root, detail_path), prev,
                                       pre_conflict_warnings, lang),
        })

    detail.write_latest(tdir, filename, summary)
    detail.regenerate_index(root, lang)

    # 프로젝트 전역 제약 문서는 이 저장이 LATEST 경쟁에서 이긴 뒤에만 만진다. 없으면
    # 단일 목록 골격을 만들고, 명시적으로 지정된 **기존 본문 산출물**만 끝에 복사한다.
    constraints_path = _ensure_active_constraints(root, name, lang)
    scratchpad_info: dict | None = None
    if scratch_topics is not None:
        # 낙서장을 켠 프로젝트(R16-H3 T5·T6·T7): 비우기는 켠 토픽만, 등재·생성본은 프로젝트 전체에서 끈다.
        if scratch_archive is not None:
            archived, rotate_warnings = _rotate_scratchpad(constraints_path, scratch_archive, lang)
            warnings.extend(rotate_warnings)
            scratchpad_info = {"archived": _rel(root, Path(archived)) if archived else None}
        if payload.get("active_constraint_entries"):
            warnings.append(messages.msg("warn_scratchpad_no_entries", lang))
    else:
        constraint_entries, entries_valid = _active_constraint_entries(
            payload.get("active_constraint_entries"), body)
        if not entries_valid or not _append_active_constraints(
                constraints_path, constraint_entries, _rel(root, detail_path), topic):
            warnings.append(messages.msg("warn_active_constraints_append_failed", lang))
        # 「모든 세션」 규칙의 생성본(CLAUDE.md·AGENTS.md)을 정본에 맞춘다(R14-H1 S5). 표시가
        # 없고 생성 절도 없는 프로젝트에서는 아무것도 쓰지 않는다. 실패해도 저장은 남는다.
        try:
            _sync_session_rules(root)
        except (OSError, UnicodeError):
            warnings.append(messages.msg("warn_session_rules_failed", lang))

    # 글로벌 CURRENT.md — 분리 실패 경계: 실패해도 상세는 보존 (test 25).
    global_info: dict = {"written": False, "skipped_reason": None}
    try:
        cur_meta = current.build_meta(root, git, created_iso)
        recent_entry = f"- {created_iso[:16].replace('T', ' ')} · {source} · {topic}: {summary}"
        gresult = current.regenerate_current(
            global_root, name, project_id, root, cur_meta,
            recent_entry=recent_entry, add_writers=[source], lang=lang,
        )
        warnings.extend(gresult.warnings)
        global_info = {
            "written": gresult.written,
            "path": gresult.path,
            "mode": gresult.mode,
            "skipped_reason": gresult.skipped_reason,
        }
    except Exception as exc:  # noqa: BLE001 — 글로벌 실패는 상세를 롤백하지 않는다.
        warnings.append(messages.msg("warn_global_write_failed", lang, exc=exc))

    resume_prompt = _resume_prompt(name, root, topic, summary, lang)
    report = _save_report(topic, status_val, name, _rel(root, detail_path), resume_prompt,
                          warnings, lang)
    return _result("save", root, name, project_id, warnings, {
        # 낙서장을 켠 토픽의 보관 결과만 싣는다 — 켜지 않은 프로젝트의 결과는 키까지 그대로다.
        **({"scratchpad": scratchpad_info} if scratchpad_info is not None else {}),
        **({"standing_exclusions": exclusion_summary} if exclusion_summary is not None else {}),
        "topic": topic,
        "status": status_val,
        "summary": summary,
        "detail_path": _rel(root, detail_path),
        "latest_path": _rel(root, latest_path),
        "concurrent_conflict": False,
        "resume_prompt": resume_prompt,
        "report": report,
        "git": git,
        "active_constraints_path": _rel(root, constraints_path),
        "global": global_info,
    })


def _normalize_save_status(raw: str | None) -> str:
    """신규 저장은 4-value 만 쓴다(미지정 시 active). 미인식은 active 로."""
    group, _ = status_mod.normalize_status(raw)
    return group


def _topic_source(root: str, summary) -> str | None:
    """토픽 LATEST 본문의 `source` 를 읽는다(reindex writers 도출용). 없으면 None."""
    tdir = detail.topic_dir(root, summary.topic)
    target = summary.latest_target
    if not target or not (tdir / target).exists():
        return None
    front, _ = detail.parse_frontmatter((tdir / target).read_text(encoding="utf-8"))
    src = front.get("source")
    return src if src in _VALID_SOURCES else None


def cmd_reindex(cwd: str, root: str | None = None, global_root: str | None = None,
                source: str | None = None) -> dict:
    """기존 active 토픽만 스캔해 글로벌 CURRENT.md 만 백필한다.

    새 detail·LATEST·INDEX 를 쓰지 않는다(정본 read-only). `.project-id` 가 없으면
    생성. 멱등(같은 입력 2회 → updated_at 외 바이트 동일). active 토픽이
    없거나 `.handoff/` 가 없으면 글로벌을 만들지 않고 사유를 반환한다.
    """
    warnings: list[str] = []
    lang = messages.resolve_lang(None)  # reindex 는 payload 가 없음 → env/locale 체인.
    writer = _validate_source(source, warnings, lang)  # None/빈값 → claude-code (cmd_save 와 동일 경로)
    global_root = global_root or _default_global_root(writer)
    resolved = repo.resolve_root(cwd, root)
    name = repo.project_name(resolved)

    base = Path(resolved) / ".handoff"
    if not base.is_dir():
        return _result("reindex", resolved, name, repo.read_project_id(resolved),
                       [messages.msg("warn_no_handoff_dir", lang)],
                       {"reindexed": False, "reason": "no .handoff", "active_topics": 0})

    topics_list = detail.scan_topics(resolved, include_archived=False, lang=lang)
    active = [t for t in topics_list if t.group in status_mod.ACTIVE_GROUPS]
    for summary in topics_list:
        if summary.warning:
            warnings.append(f"[{summary.topic}] {summary.warning}")
    if not active:
        return _result("reindex", resolved, name, repo.read_project_id(resolved),
                       warnings + [messages.msg("warn_no_active_topics", lang)],
                       {"reindexed": False, "reason": "no active topics", "active_topics": 0})

    project_id = repo.ensure_project_id(resolved)
    if repo.project_id_uncommitted(resolved):
        warnings.append(messages.msg("warn_project_id_uncommitted_reindex", lang))

    git = repo.git_meta(resolved)
    created_iso = repo.iso8601(repo.now_local())
    add_writers = sorted({s for t in active if (s := _topic_source(resolved, t))})

    global_info: dict = {"written": False}
    try:
        cur_meta = current.build_meta(resolved, git, created_iso)
        gresult = current.regenerate_current(
            global_root, name, project_id, resolved, cur_meta,
            recent_entry=None, add_writers=add_writers, lang=lang,
        )
        warnings.extend(gresult.warnings)
        global_info = {
            "written": gresult.written, "path": gresult.path,
            "mode": gresult.mode, "skipped_reason": gresult.skipped_reason,
        }
    except Exception as exc:  # noqa: BLE001 — 백필 실패는 정본을 건드리지 않는다.
        warnings.append(messages.msg("warn_reindex_failed", lang, exc=exc))

    return _result("reindex", resolved, name, project_id, warnings, {
        "reindexed": global_info.get("written", False),
        "global": global_info,
        "active_topics": len(active),
    })


def cmd_list(cwd: str, root: str | None = None, include_archived: bool = False) -> dict:
    resolved = repo.resolve_root(cwd, root)
    name = repo.project_name(resolved)
    lang = messages.resolve_lang(None)  # list 는 payload 가 없음 → env/locale 체인.
    topics_list = detail.scan_topics(resolved, include_archived=include_archived, lang=lang)
    items = [
        {
            "topic": t.topic, "status": t.group, "summary": t.summary,
            "date": t.date, "archived": t.archived, "warning": t.warning,
        }
        for t in topics_list
    ]
    return _result("list", resolved, name, repo.read_project_id(resolved), [], {"topics": items})


def cmd_find(cwd: str, keyword: str, root: str | None = None,
             global_roots: list[str] | None = None) -> dict:
    """프로젝트 로컬 검색. global_roots 가 주어지면 그 루트들을 read-only 검색."""
    resolved = repo.resolve_root(cwd, root)
    name = repo.project_name(resolved)
    matches: list[dict] = []
    needle = keyword.lower()

    if global_roots:
        # 글로벌: 각 스코프(예: ~/projects) 하위 트리에서 모든 `.handoff/` 를 찾아 검색.
        handoff_dirs: list[Path] = []
        for scope in global_roots:
            scope_path = Path(scope)
            if not scope_path.is_dir():
                continue
            direct = scope_path / ".handoff"
            if direct.is_dir():
                handoff_dirs.append(direct)
            for found in scope_path.rglob(".handoff"):
                if found.is_dir():
                    handoff_dirs.append(found)
        bases = list(dict.fromkeys(handoff_dirs))  # dedup, 순서 유지
    else:
        local = Path(resolved) / ".handoff"
        bases = [local] if local.is_dir() else []

    for base in bases:
        for path in base.rglob("*.md"):
            # 낙서장 보관 파일은 정본이 아니다(R16-H3 T9).
            if _SCRATCHPAD_ARCHIVE in path.relative_to(base).parts[:1]:
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                continue
            if needle in text.lower():
                matches.append({"root": str(base.parent), "path": str(path)})
    return _result("find", resolved, name, repo.read_project_id(resolved), [],
                   {"keyword": keyword, "matches": matches, "read_only": True})


def _previous_save_boundary(root: str, topic: str) -> tuple[str | None, int, str | None]:
    """직전 저장본의 `created` · 마지막 변곡점 번호 · 그것을 쓴 세션(`writer_session`).

    한 세션에서 두 번 이상 저장할 때 「직전 핸드오프 이후」만 정리하려면 경계가 필요하다.
    그 경계는 **직전 저장본의 저장 시각**이라 사람 판단이 안 들어간다. 번호도 함께 돌려서
    이어지는 저장본이 1번부터 다시 세지 않게 한다(색인에서 번호가 충돌하면 못 읽는다).

    `writer_session` 을 같이 돌려주는 이유: **직전 저장이 같은 세션이면 중복이 아니라 델타다.**
    이 값이 없으면 어댑터가 「이미 LATEST 가 있다」만 보고 재저장을 거부한다 — 실제로
    그렇게 거부했다(2026-08-17 실측). 두 경우는 처분이 정반대인데 겉모습이 같다:

    | 직전 저장 | 뜻 | 처분 |
    |---|---|---|
    | `writer_session` 이 지금 세션과 **같다** | 같은 세션의 2회차 | **델타 저장**(진행) |
    | **다르다**(또는 없다) | 다른 세션의 체인 | 기존 동시성 경로 |
    """
    tdir = detail.topic_dir(root, topics.normalize_topic(topic))
    target = detail.read_latest_target(tdir)
    if not target or not (tdir / target).exists():
        return None, 0, None
    front, body = detail.parse_frontmatter((tdir / target).read_text(encoding="utf-8"))
    # 이어 매길 번호는 **결정 ID** 의 최대값이다(변곡점 번호였던 것을 대체).
    numbers = []
    for heading in ("Decisions", "Unapproved Proposals"):
        for item in detail.parse_decisions(detail.extract_section_block(body, heading)):
            tail = item["id"].rsplit("-", 1)[-1]
            if tail[:1] in ("D", "L") and tail[1:].isdigit():
                numbers.append(int(tail[1:]))
    last_number = max(numbers, default=0)

    def _val(key):
        v = front.get(key)
        return v if v and v != "null" else None

    return _val("created"), last_number, _val("writer_session")


#: 끊긴 이음매의 사유별 문구. 없는 사유는 일반 문구로 떨어진다 — 새 사유가 생겨도
#: 경고가 사라지지 않게(조용해지지 않게) 기본값 쪽이 안전한 방향이다.
_CHAIN_GAP_MESSAGES = {
    "predecessor_missing": "warn_compact_chain_broken",
    "unreadable": "warn_compact_chain_unreadable",
    # 저장 경로만 낸다(`_save_transcripts`). `utterances` 는 못 찾으면 `ok: false` 와
    # `tried` 로 따로 끝나므로 이 사유를 만나지 않는다.
    "transcript_not_found": "warn_save_transcript_not_found",
}


def cmd_utterances(cwd: str, session_id: str | None, root: str | None = None,
                   transcript: str | None = None, topic: str | None = None,
                   since: str | None = None, fmt: str = "claude",
                   scope: str = "auto") -> dict:
    """사용자 발화 대장 — 어댑터가 **다른 절을 쓰기 전에** 받아 간다.

    어댑터는 이 대장의 모든 `uid` 를 한 번씩 처분해야 한다(`#n` 또는 `유지`). 그러면
    **빠뜨린 변곡점이 사라지는 대신 잘못된 라벨로 남는다** — 지금은 누락이 흔적을 안 남긴다.

    **U-ID 를 CLI 가 발급하는 것이 핵심이다.** 모델이 스스로 매기면 다시 자기 신고라
    증거가 안 된다.

    못 찾으면 `ok: false` 로 소리 나게 실패한다 — 빈 대장을 조용히 내면 「전수」가 거짓이 된다.

    `scope` 가 범위를 정한다. **사용자가 못박으면 기존 저장본이 있든 없든 그대로 실행한다** —
    「이거 중복 아닌가」를 모델이 추론하다 저장을 통째로 거부한 사고가 있었다(2026-08-17).

    | `scope` | 뜻 |
    |---|---|
    | `full` | 세션 전체. 직전 저장이 있어도 무시하고 번호를 1부터 다시 센다 |
    | `delta` | 직전 저장 이후만. **직전 저장이 다른 세션이어도** 강제한다 |
    | `auto` | 직전 저장이 같은 세션이면 델타, 아니면 전체(기본값) |

    `auto` 를 기본으로 둔 이유: 대부분은 한 세션 한 번 저장이고, 그때 `full` 을 매번 치게 하면
    플래그가 의례가 된다. 판단이 필요한 자리에서만 사용자가 못박는다.

    세션 값은 저장과 **같은 함수**(`_session_axis`)로 정한다 — Claude 형식이면
    `CLAUDE_CODE_SESSION_ID` 가 `session_id` 인자를 이긴다. 둘이 갈리면 어댑터가 받는
    대장과 저장이 싣는 대장이 서로 다른 전사에서 나온다.
    """
    resolved = repo.resolve_root(cwd, root)
    name = repo.project_name(resolved)
    lang = messages.resolve_lang(None)
    session_id, overridden = _session_axis(session_id, fmt)
    head_warnings = ([_session_warning(session_id, overridden, lang, fmt)]
                     if overridden else [])
    try:
        path = transcript_mod.derive_transcript_path(session_id, cwd, transcript, fmt)
    except transcript_mod.TranscriptNotFound as exc:
        out = _result("utterances", resolved, name, repo.read_project_id(resolved),
                      head_warnings + [messages.msg("warn_transcript_not_found", lang,
                                                    session_id=session_id or "-")],
                      {"found": False, "tried": exc.tried, "utterances": [], "count": 0})
        out["ok"] = False
        return out

    # 경계: 명시 `since` > 토픽의 직전 저장본 `created` > 없음(세션 전체).
    prev_created, prev_last_number, prev_session = (None, 0, None)
    if topic:
        prev_created, prev_last_number, prev_session = _previous_save_boundary(resolved, topic)
    # **압축 체인을 먼저 구한다** — 아래 `same_session` 판정과 대장 읽기가 둘 다 쓴다.
    # 자동압축이 대화를 여러 전사로 가르면 `--session` 이 가리키는 파일에는 뒷부분만
    # 있고 앞부분은 옛 파일에 남는다. 안 읽으면 대장이 뒷부분만 덮고도 「세션 전체」라고
    # 말한다(실측 277건 중 54건 — madi r75e).
    chain, chain_gaps = transcript_mod.compact_chain(path, fmt=fmt)
    # 같은 세션이 이미 이 토픽에 저장했다 = 중복이 아니라 **델타 2회차**다.
    #
    # **문자열 동일성만 보면 안 된다.** 자동압축이 돌면 같은 대화인데 세션 아이디가
    # 바뀐다. 그때 `full` 로 갈리면 직전 저장에서 이미 정리한 앞부분이 통째로 다시
    # 실리고 두 저장본의 U-ID 가 충돌한다 — 「두 번째 저장본의 대장이 U0043… 로
    # 시작해 델타임이 드러난다」가 성립하지 않는다. 체인에 속한 전사면 같은 대화다.
    chain_sessions = {member.stem for member in chain}
    same_session = bool(prev_session) and (prev_session == session_id
                                           or prev_session in chain_sessions)

    if scope not in ("auto", "delta", "full"):
        raise ValueError(f"알 수 없는 scope: {scope} (auto|delta|full)")
    # `auto` 만 추론한다. 사용자가 못박은 `delta`·`full` 은 직전 저장본의 존재·소유와 무관하게
    # 그대로 실행한다 — 그게 이 플래그의 존재 이유다.
    resolved_scope = scope if scope != "auto" else ("delta" if same_session else "full")

    if since:
        boundary = since          # 명시 시각이 가장 세다
    elif resolved_scope == "delta":
        boundary = prev_created   # 직전 저장이 없으면 None → 결과적으로 전체
    else:
        boundary = None
    # `full` 이면 번호를 1부터 다시 센다 — 이어 쓸 것이 없다.
    continue_from = prev_last_number if resolved_scope == "delta" else 0
    # 체인(경계 줄의 `logicalParentUuid` 로 찾은 앞 전사들)을 **오래된 것부터** 이어
    # 읽는다. **못 읽은 것만 빼고 나머지는 읽는다.** 예외로 받아 통째로 물러서면 읽을 수
    # 있는 전사까지 버린다 — 실측으로 3단 체인에서 중간 하나가 잠기자 어댑터는
    # 3세대만 받고 저장은 1·3세대를 받아, 이 라운드가 세운 「두 대장이 같다」가
    # 다시 깨졌다. 저장 경로와 **같은 판독 함수**를 쓴다.
    reading = transcript_mod.read_session(
        chain, transcript_mod.parse_ts(boundary), fmt=fmt)
    rows = reading["rows"]
    # 저장과 같은 함수로 가른다. 못 읽은 전사를 빼기 **전** 체인으로 판정한다.
    no_input = _no_readable_input(chain, reading)
    if reading["unreadable"]:
        lost = set(reading["unreadable"])
        chain_gaps = chain_gaps + [
            {"reason": "unreadable", "logical_parent": "", "trigger": None,
             "after": member} for member in reading["unreadable"]]
        chain = [member for member in chain if member.name not in lost]
    # 원문(`text`)은 **돌려주지 않는다.** 저장 시점의 세션은 이미 그 발화를 컨텍스트에
    # 들고 있으므로(핸드오프는 자동압축 전에 한다) 원문을 되돌려주는 것은 순수 중복이고,
    # 대장의 일은 「내용 공급」이 아니라 「전수 열거」다.
    #
    # 실측된 사고: 원문까지 실어 55KB(≈18k 토큰)를 반환했고, 컨텍스트 96% 세션에서 대장을
    # 부르자 **그 자리에서 자동압축이 돌았다** — 대장이 압축을 막으려고 만든 장치인데
    # 스스로 압축을 일으켰다. 원문을 빼면 같은 세션이 20KB 로 떨어진다.
    manifest_rows = rows
    rows = [{"uid": r["uid"], "kind": r["kind"], "ts": r["ts"],
             "excerpt": transcript_mod.excerpt(r["text"])} for r in rows]
    user_rows = [r for r in rows if r["kind"] == "user"]
    # **요약이 덮을 구간을 여기서도 낸다.** 저장은 이 값을 이미 계산해 본문에 박지만,
    # 그것은 **저장이 끝난 뒤**라 요약을 쓰는 쪽은 볼 수 없다. 실측 사고: 그래서 한
    # 저장본이 같은 구간을 요약과 원문 꼬리에 두 번 실었다(이중 가중). 저장과 **같은
    # 함수·같은 꼬리 조건**을 쓰므로 입력이 같으면 값이 같다.
    # 꼬리도 위 판독 결과를 그대로 쓴다. 앞 판은 대장을 읽고 체인을 거른 뒤 다시 읽어,
    # 두 판독 사이 파일 상태가 바뀌면 같은 U-ID 가 서로 다른 발화를 가리켰다. 한 명령의
    # 대장·꼬리·요약 집합은 반드시 이 한 스냅샷에서 함께 나온다.
    recap_span = detail.recap_span(manifest_rows, reading["tail"])
    open_principles = []
    if topic:
        tdir = detail.topic_dir(resolved, topics.normalize_topic(topic))
        open_principles = [
            {"id": pid, "principle": text.splitlines()[-1].strip()}
            for pid, text in principles.read_open(tdir, detail.read_latest_target(tdir)).items]
    # 이음매가 끊겼으면 **소리 낸다.** 이 자리를 조용히 두면 부분 커버리지가 전수로
    # 보고되고, 그것이 이 대장 전체를 무의미하게 만든다.
    # 사유가 달라도 결론은 하나다 — 앞 구간이 이 대장에 없다. 다만 **무엇을 해야
    # 하는지**가 달라서 문구를 가른다(옛 전사를 직접 주기 / 읽기 권한을 보기).
    warnings = head_warnings + [
        messages.msg(_CHAIN_GAP_MESSAGES.get(gap.get("reason"),
                                            "warn_compact_chain_incomplete"),
                     lang, after=gap["after"],
                     logical_parent=gap["logical_parent"])
        for gap in chain_gaps]
    if no_input:
        warnings.append(messages.msg("warn_no_readable_input", lang,
                                     transcript=path.name))
    return _result("utterances", resolved, name, repo.read_project_id(resolved), warnings, {
        "found": True,
        "transcript": str(path),
        # 실제로 읽은 전사 전부(오래된 것부터). 파일 하나면 압축이 안 걸린 세션이다.
        "transcript_chain": [p.name for p in chain],
        # **커버리지는 `scope` 와 다른 축이다.** `scope` 는 「어디부터 덮기로 했나」이고
        # 이것은 「덮기로 한 것을 실제로 다 읽었나」다. 끊긴 이음매가 있으면 `partial`
        # 이며, 그때 `scope: "full"` 을 전수로 읽으면 안 된다. 다 읽었는데 전사 전체에서
        # 읽은 입력이 0건이면 `no_input` 이다(R9-H2 S5) — 빈 대장은 전수의 증거가 아니다.
        "coverage": ("partial" if chain_gaps
                     else "no_input" if no_input else "complete"),
        "coverage_gaps": chain_gaps,
        # 요약이 덮을 구간의 경계. `null` 이면 꼬리와 겹치는 자리를 못 찾았다는 뜻이고
        # 그때는 전 구간을 요약한다 — 저장본 문면과 같은 규칙이다.
        # **요약이 덮어야 할 UID 목록.** 비면 요약을 쓰지 않는다 — 대장이 통째로 아래
        # 대화 꼬리에 원문으로 있다는 뜻이다. 값 하나로 「구간·전체·없음」 셋을 눌러
        # 담으려다 조건이 판마다 늘었고, 목록으로 두면 세 경우가 저절로 갈린다.
        "recap_span": recap_span,
        "session_id": session_id,
        "format": fmt,
        # 델타 저장 지원: 이 대장이 어느 시점 이후인지, 번호를 몇 번부터 이어야 하는지.
        "since": boundary,
        "is_delta": bool(boundary),
        "continue_from": continue_from,
        # 어댑터가 「이미 저장돼 있으니 중복」이라고 스스로 거부하지 않도록, 판별을 값으로 준다.
        "prev_session": prev_session,
        "same_session_resave": same_session,
        # `auto` 가 무엇으로 갈렸는지, 사용자가 못박았는지를 그대로 드러낸다.
        "scope": resolved_scope,
        "scope_forced": scope != "auto",
        # 원칙 후보(R17) 안내를 대장과 함께 준다. 어댑터 설치본은 코어보다 늦게 바뀌므로, 저장마다
        # 반드시 부르는 이 출력에 실어야 저장하는 세션에 닿는다. 열린 후보는 다음 저장에 CLI 가
        # 이어 실으니 다시 넘기지 않게 보여 준다.
        "principle_guide": messages.msg("principle_guide", lang),
        "open_principle_candidates": open_principles,
        "utterances": rows,
        "count": len(rows),
        "user_count": len(user_rows),
    })


def cmd_decisions(cwd: str, root: str | None = None, decision_id: str | None = None,
                  include_archived: bool = False) -> dict:
    """결정 색인 — 모든 저장본의 `## Decisions`·`## Unapproved Proposals` 에서 ID 를 모은다.

    읽기 전용이다. 파일을 만들지 않고 인덱스를 갱신하지 않는다.

    **관계는 새 결정 쪽에 적히고 옛 문서는 안 건드린다**(소급 재작성 금지). 그래서 역방향은
    여기서 **파생**한다 — `madi-r75-D1` 을 조회하면 `[RESOLVED BY madi-r75e-D3]` 가 뜬다.
    `INDEX 는 파생` 원칙과 같다.

    `decision_id` 를 주면 그 결정의 **일생**만 낸다 — 언제 정해졌고, 무엇을 가리켰고,
    무엇이 그것을 뒤집었나. 그 ID 자신의 행에는 `full_text`(인용·해석까지 항목 원문)가
    붙는다(R16-H4). 그것을 가리키는 다른 결정은 머리줄만 내고, 전체 조회에는 붙이지 않는다.

    **중복 제거를 하지 않는다.** 한 세션을 여러 번 저장하면 같은 결정이 여러 본문에 나타나는데,
    합치려면 「같은 결정인가」를 판정해야 하고 그 판단이 끼는 순간 기준이 흔들린다.
    """
    resolved = repo.resolve_root(cwd, root)
    name = repo.project_name(resolved)
    snapshot = _decision_ledger_snapshot(resolved, include_archived)
    rows = snapshot["rows"]

    if decision_id:
        rows = [r for r in rows
                if r["id"] == decision_id
                or any(rel["target"] == decision_id for rel in r["relations"])]
    for row in rows:
        if row["id"] != decision_id:
            del row["full_text"]
    return _result("decisions", resolved, name, repo.read_project_id(resolved), [],
                   {"items": rows, "count": len(rows), "decision_id": decision_id,
                    "include_archived": include_archived, "read_only": True,
                    # 재개와 같은 무결성 포함 스냅샷의 증거다. 부분 행을 완전한
                    # 결정 색인으로 오해하지 않도록 소비자에게도 보존한다.
                    "complete": snapshot["complete"],
                    "topology": snapshot["topology"]})

#: frontmatter 만 보려고 파일 머리에서 읽는 바이트. 저장본은 100KB 를 넘기도 하는데
#: 프로젝트 하나에 수백 개가 쌓인다 — 전문을 읽으면 조회 한 번이 수십 MB 가 된다.
_FRONTMATTER_PEEK = 4096


def _front_value(front: dict, key: str) -> str | None:
    """frontmatter 값 하나. 문자열 `"null"` 은 **없음**이다.

    파서가 yaml 을 안 쓰고 `key: value` 를 그대로 읽으므로 `null` 이 문자열로 온다.
    이 변환을 빼먹으면 「없음」이 「값이 'null' 인 것」으로 읽혀 미상 안내가 안 뜬다.
    """
    value = (front.get(key) or "").strip()
    return value if value and value != "null" else None


def cmd_last_saved(cwd: str, session: str, root: str | None = None,
                   include_archived: bool = False) -> dict:
    """그 세션이 **마지막으로 저장한** 토픽 하나. 읽기 전용이다.

    **재개 기준이 아니라 저장 기준이다.** 이름을 그렇게 지은 이유가 있다 — 재개는
    아무 파일도 쓰지 않는 것이 계약이라 「누가 무엇을 재개했나」는 남는 자리가 없다.
    남는 것은 `save` 가 frontmatter 에 박는 `writer_session` 뿐이고, 이 명령은 그
    이미 있는 사실을 조회 표면 하나로 낼 뿐 새 상태를 만들지 않는다.

    소비자(madi R48f)는 훅에서 받은 세션 아이디로 「이 세션이 어느 라운드인가」를
    묻는다. **그 아이디는 런타임 축이어야 한다** — Claude Code 훅 payload 의
    `session_id`, 전사 파일명과 같은 값이다. cross-session 메시지 주소(`local_…`)는
    다른 축이라 그것으로 조회하면 전부 못 찾는다(실측으로 두 값이 완전히 다르다).

    못 찾으면 **오류가 아니라 `topic: None`** 이다. 아직 한 번도 저장하지 않은
    세션은 정상 상태이지 실패가 아니다.

    찾으면 그 저장본의 `work_id`(조직이 이 작업을 부르는 이름)도 함께 낸다.
    소비자는 세션 아이디밖에 없는 자리에서 그것을 묻는데, 남은 경로가 이것뿐이다
    — 토픽에서 유추하는 길은 사용자가 기각했고(토픽은 AI 가 짓는 파일 축이다),
    소비자가 직접 frontmatter 를 읽는 길은 표기가 바뀔 때 조용히 어긋난다.
    """
    resolved = repo.resolve_root(cwd, root)
    wanted = (session or "").strip()
    best: tuple[str, str, dict] | None = None       # (created, topic, meta)

    for tdir, topic, archived in detail.iter_topic_dirs(resolved, include_archived):
        for path in sorted(tdir.glob("*.md")):
            if not detail._BODY_FILE_RE.match(path.name):
                continue                            # LATEST.md 등 포인터는 본문이 아니다
            try:
                with path.open(encoding="utf-8") as handle:
                    head = handle.read(_FRONTMATTER_PEEK)
            except (OSError, UnicodeError):
                continue
            front, _body = detail.parse_frontmatter(head)
            if (front.get("writer_session") or "").strip() != wanted or not wanted:
                continue
            # 정본은 frontmatter 의 `created` 다. 다만 그 값은 **초 단위**라 한 세션이
            # 두 토픽을 잇달아 저장하면 같은 값이 나온다(시험이 실제로 잡았다). 그때는
            # 파일 mtime 을 보조로 쓴다 — 완벽하진 않지만(복사·이관에서 바뀐다) 초 안쪽을
            # 가를 유일한 사실이고, 못 가르는 채 앞의 것을 이기게 두는 것보다 낫다.
            created = (front.get("created") or path.name)
            try:
                mtime = path.stat().st_mtime
            except OSError:
                mtime = 0.0
            if best is None or (created, mtime) > best[0]:
                best = ((created, mtime), topic,
                        {"archived": archived, "source": _rel(resolved, path),
                         "created": front.get("created") or None,
                         # 소비자가 세션 아이디 하나로 「이 세션이 무슨 작업인가」까지
                         # 받는다. 이미 파싱한 frontmatter 에서 한 줄 더 꺼낼 뿐이라
                         # 새 상태를 만들지 않는다. 미선언이면 `None` 이고 `found` 는
                         # 그대로 참이다 — 선언하지 않은 저장본은 정상이지 실패가 아니다.
                         "work_id": _front_value(front, "work_id")})

    name = repo.project_name(resolved)
    payload = ({"session": wanted, "topic": None, "found": False, "read_only": True}
               if best is None else
               {"session": wanted, "topic": best[1], "found": True,
                "read_only": True, **best[2]})
    return _result("last-saved", resolved, name,
                   repo.read_project_id(resolved), [], payload)


def cmd_negative(cwd: str, root: str | None = None,
                 include_archived: bool = False) -> dict:
    """부정 색인 — 실패·폐기만 모은다. **「이거 해봤나?」** 에 답한다.

    이 프로젝트가 이미 겪은 *"다음 세션이 같은 것을 다시 제안한다"* 를 직접 막는 것이 목적이다.

    모으는 곳 넷:
    - `## Failed Attempts` 전문
    - `## Not Tried Yet` 전문 (검토했으나 아직 안 한 것)
    - `## Incidents` 전문 — **「이거 전에도 났나」** 가 「이거 해봤나」와 같은 질문이다
    - 죽은 결정 — 관계 토큰 Ⓐ군(`REVERSES`·`SUPERSEDES`·`ABANDONS`)이 가리킨 것

    읽기 전용이다.
    """
    resolved = repo.resolve_root(cwd, root)
    name = repo.project_name(resolved)
    rows: list[dict] = []
    for topic, archived, path in _chain_bodies(resolved, include_archived):
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        front, body = detail.parse_frontmatter(text)
        created = front.get("created") or ""
        base = {"created": created, "topic": topic, "archived": archived,
                "source": _rel(resolved, path)}
        for heading, key in (("Failed Attempts", "failed_attempts"),
                             ("Not Tried Yet", "not_tried"),
                             ("Incidents", "incidents")):
            block = detail.extract_section_block(body, heading)
            # 기본 placeholder(「특별히 막힌 시도 없음」)를 실패로 담으면 색인이 소음으로 찬다.
            # 저장 언어를 모를 수 있으므로 **모든 언어의 기본값**과 대조한다.
            # 절 주석(`>` 줄)은 CLI 가 넣은 안내라 내용이 아니다 — 벗기고 대조한다.
            # 안 벗기면 주석 있는 절(Incidents 등)의 기본값이 영영 placeholder 로 안 잡힌다.
            content = "\n".join(line for line in block.splitlines()
                                if not line.lstrip().startswith(">")).strip()
            if content and not _is_placeholder(content, f"{key}_default"):
                rows.append({**base, "kind": heading, "body": content})

    # `dead` 만 — `resolved` 는 달성된 목표라 부정 색인에 들어가면 정반대 답이 된다.
    # 관계 기반 부정 결과는 반드시 결정 색인에서 파생한다. 사고 원문 블록은 위에서
    # 가시성만 보존하며 ID나 관계를 다시 해석하지 않는다.
    killed = [r for r in cmd_decisions(cwd, root, None, include_archived)["items"]
              if r["state"] == "dead"]
    for row in killed:
        rows.append({"created": row["created"], "topic": row["topic"],
                     "archived": row["archived"], "source": row["source"],
                     "kind": "Killed Decision", "body": f"{row['id']} {row['text']}",
                     "killed_by": row["incoming"]})
    rows.sort(key=lambda r: (r["created"], r["kind"]))
    return _result("negative", resolved, name, repo.read_project_id(resolved), [],
                   {"items": rows, "count": len(rows),
                    "include_archived": include_archived, "read_only": True})


def _body_contract_generation(front: dict) -> str:
    """v6 세대 표지. 키 없음만 legacy이고 나머지 불명값은 추측하지 않는다."""
    if "body_contract" not in front:
        return "legacy"
    return "current" if str(front.get("body_contract")).strip() == "1" else "unsupported"


def _live_changed_paths(root: str, git: dict) -> list[str] | None:
    """`git status`가 보고한 경로 목록만 반환한다. 해시·fingerprint는 만들지 않는다.

    **알 수 없으면 `None` 이다**(Git 이 아님·`git status` 실패, R14-H1 S4). 빈 목록은
    확인된 0건만 뜻한다. JSON `live_changed_paths` 는 계약대로 빈 배열로 낸다(§4-b).
    """
    if not git["is_git"]:
        return None
    proc = repo.run_git(root, "status", "--porcelain=v1", "-z")
    if proc.returncode != 0:
        return None
    raw = proc.stdout
    parts = raw.split("\0")
    paths: list[str] = []
    i = 0
    while i < len(parts):
        entry = parts[i]
        if len(entry) >= 4:
            paths.append(entry[3:])
            # rename/copy는 두 경로를 모두 보존한다. status v1 -z의 두 번째 토큰은
            # 이전 경로이며, 대상 겹침 판단에 어느 쪽도 버리면 안 된다.
            if entry[:2].strip() in {"R", "C"} and i + 1 < len(parts) and parts[i + 1]:
                paths.append(parts[i + 1])
                i += 1
        i += 1
    return paths


def _live_relation(front: dict, git: dict) -> str:
    """v6 §4.3의 여섯 단계 우선순위. 비교 불능은 같음으로 추정하지 않는다."""
    if not git["is_git"]:
        return "not_git"
    saved_commit = front.get("git_commit")
    saved_branch = front.get("git_branch")
    saved_dirty = str(front.get("git_dirty") or "").lower()
    if not saved_commit or saved_commit == "null" or not saved_branch or saved_branch == "null" \
            or saved_dirty not in {"true", "false"}:
        return "unknown"
    current_commit, current_branch = git.get("commit"), git.get("branch")
    if not current_commit or not current_branch:
        return "unknown"
    commit_same = current_commit.startswith(saved_commit) or saved_commit.startswith(current_commit)
    if not commit_same or saved_branch != current_branch:
        return "diverged"
    current_dirty = "true" if git.get("dirty") else "false"
    if saved_dirty != current_dirty:
        return "diverged"
    return "uncertain" if current_dirty == "true" else "same"


def _constraint_paths(constraints: str) -> list[str]:
    """CLI가 append한 ``문서: `path``` 표식만 읽기 목록으로 올린다.

    재개는 **범위로 거른 뒤의** 글을 넘긴다 — 다른 토픽 범위 항목의 문서는 여기 오지 않는다.
    """
    return re.findall(r"(?m)^  - 출처: .*? · 문서: `([^`\r\n]+)`\s*$", constraints)


#: 필독 선언(R16 S1). 프로젝트 `ACTIVE-CONSTRAINTS.md` 의 이 한 줄이 필독 목록이 든 대장을
#: 가리킨다 — 목록 자체는 대장(마스터 대장)이 정본이고, 여기 사본을 두지 않는다.
_MUST_READ_DECL = re.compile(
    r'<!--\s*handoff:must-read\s+ledger="([^"\r\n]+)"\s+topics="([^"\r\n]*)"\s*-->')
#: 대장 안 필독 구간의 표지 두 줄.
_MUST_READ_BEGIN = "<!-- handoff:must-read -->"
_MUST_READ_END = "<!-- /handoff:must-read -->"
#: 필독 경로의 주 자리표시(R16-H1). 선언된 필독 구간에 실제로 쓰이는 것은 이것 하나다.
_MUST_READ_ISO_WEEK = "<ISO 주>"


#: 필독 문서 안의 덜어내기 표지(R18 S3·S4). 표지는 문서 주인이 단다 — 없으면 전문 그대로다.
_CORE_BEGIN_RE = re.compile(r"(?m)^[ \t]*<!--\s*handoff:core\s*-->[ \t]*$")
_CORE_END_RE = re.compile(r"(?m)^[ \t]*<!--\s*/handoff:core\s*-->[ \t]*$")
_OPEN_TITLES_RE = re.compile(r"(?m)^[ \t]*<!--\s*handoff:open-titles\s*-->[ \t]*$")
_OPEN_TITLE_LINE_RE = re.compile(r"^- \[ \] \*\*.+?\*\*")


def _trim_must_read_doc(doc: str, raw: str, lang: str) -> str:
    """표지가 있는 필독 문서만 덜어 싣는다. 표지가 없거나 어긋나면 **전문**이다(조용히 비우지 않는다).

    - `<!-- handoff:core -->`…`<!-- /handoff:core -->`: 그 구간 + 구간 밖 `## ` 제목·경로 한 줄. 닫는 표지가
      없거나 시작·닫힘이 둘 이상·짝 불일치·닫힘이 앞서면 전문 + 경고 한 줄.
    - `<!-- handoff:open-titles -->`: `> ## ` 소제목과 `- [ ] **제목**` 만 + 개수·경로 한 줄(표지가 둘 이상이면 전문 + 경고). 둘 다 있으면 core 가 먼저다.
    """
    begins, ends = list(_CORE_BEGIN_RE.finditer(doc)), list(_CORE_END_RE.finditer(doc))
    if begins or ends:
        if len(begins) == 1 and not ends:
            return doc.rstrip("\n") + "\n" + messages.msg("resume_must_read_core_unclosed", lang, path=raw)
        if len(begins) != 1 or len(ends) != 1 or ends[0].start() < begins[0].end():
            # 표지가 둘 이상이거나 짝이 안 맞으면 어느 구간이 핵심인지 모른다 — 덜지 않고 전문 + 경고.
            return doc.rstrip("\n") + "\n" + messages.msg("resume_must_read_marker_mismatch", lang,
                                                             marker="handoff:core", path=raw)
        begin, end = begins[0], ends[0]
        core = doc[begin.end():end.start()].strip()
        if core:
            outside = doc[:begin.start()] + "\n" + doc[end.end():]
            titles = re.findall(r"(?m)^## +(.+?)\s*$", outside)
            return core + "\n\n" + messages.msg("resume_must_read_core_titles", lang, path=raw,
                                                 titles=" · ".join(titles) if titles
                                                 else messages.msg("resume_none", lang))
        return doc
    if len(_OPEN_TITLES_RE.findall(doc)) > 1:  # open-titles 는 닫는 표지가 없다 — 둘 이상이 곧 어긋남
        return doc.rstrip("\n") + "\n" + messages.msg("resume_must_read_marker_mismatch", lang,
                                                         marker="handoff:open-titles", path=raw)
    if _OPEN_TITLES_RE.search(doc):
        kept, opened = [], 0
        for line in doc.split("\n"):
            if line.startswith("> ## "):
                kept.append(line.rstrip())
            elif (m := _OPEN_TITLE_LINE_RE.match(line)):
                kept.append(m.group(0))
                opened += 1
        if opened:
            return "\n".join(kept) + "\n\n" + messages.msg("resume_must_read_open_titles", lang,
                                                              count=opened, path=raw)
    return doc


def _must_read_parts(constraints: str, topic: str, root: str,
                     lang: str) -> list[tuple[str, str, bool]]:
    """재개 때 원본에서 읽은 필독 — `(라벨, 글, 전문인가)` 목록. 선언이 없거나 토픽이 대상이 아니면 빈 목록.

    셋째 값은 대장 구간이 아니라 그 구간이 가리키는 문서를 원본에서 읽어 실은 부품이다(R16-H3 S1).

    통솔 판별을 작업 식별자로 하지 않는다 — 통솔 재개의 작업 식별자는 `미상` 일 수 있다.
    읽지 못한 것은 조용히 빼지 않고 경로와 이유를 한 줄로 남긴다(A2). 라벨이 빈 항목이 그 줄이다.
    """
    decl = _MUST_READ_DECL.search(constraints or "")
    if not decl or topic not in re.split(r"[\s,]+", decl.group(2).strip()):
        return []

    def path_of(raw: str) -> Path:
        p = Path(raw)
        return p if p.is_absolute() else Path(root) / raw

    def unreadable(raw: str, reason: str) -> tuple[str, str, bool]:
        return ("", messages.msg("resume_must_read_unreadable", lang, path=raw, reason=reason),
                False)

    def read(raw: str) -> tuple[str | None, str]:
        try:
            return path_of(raw).read_text(encoding="utf-8"), ""
        except FileNotFoundError:
            return None, messages.msg("resume_must_read_missing", lang)
        except (OSError, UnicodeDecodeError) as exc:
            return None, f"{type(exc).__name__}: {exc}"

    ledger = decl.group(1)
    text, reason = read(ledger)
    if text is None:
        return [unreadable(ledger, reason)]
    start = text.find(_MUST_READ_BEGIN)
    end = text.find(_MUST_READ_END, start + len(_MUST_READ_BEGIN)) if start >= 0 else -1
    if start < 0 or end < 0:
        return [unreadable(ledger, messages.msg("resume_must_read_no_marker", lang))]
    region = text[start + len(_MUST_READ_BEGIN):end].strip()
    parts = [(messages.msg("resume_source_must_read_region", lang, path=ledger), region, False)]
    # `<ISO 주>` 는 재개 시점 현지 ISO 주(`2026-W50`)로 푼다(R16-H1) — 주마다 파일이 바뀌는 대장.
    iso = repo.now_local().isocalendar()
    week = f"{iso[0]}-W{iso[1]:02d}"
    for raw in dict.fromkeys(p.replace(_MUST_READ_ISO_WEEK, week)
                             for p in re.findall(r"`([^`\r\n]+\.md)`", region)):
        doc, reason = read(raw)
        parts.append(unreadable(raw, reason) if doc is None else
                     (messages.msg("resume_source_must_read_doc", lang, path=raw),
                      _trim_must_read_doc(doc, raw, lang), True))
    return parts


#: 관리지침 규칙의 대상 표시(R14-H1 S5). 표시는 정본 소유자가 단다 — CLI 는 읽기만 한다.
#: 표시 없는 항목은 분류를 모르므로 **어느 재개에서도 빼지 않는다.**
_RULE_TAGS = (("[통솔 전용]", "chair"), ("[chair only]", "chair"),
              ("[모든 세션]", "all"), ("[all sessions]", "all"))

#: 「모든 세션」 규칙이 실리는 시작 컨텍스트 — Claude Code 는 `CLAUDE.md`, Codex 는 `AGENTS.md`.
_SESSION_RULE_FILES = ("CLAUDE.md", "AGENTS.md")
_RULES_BEGIN = "<!-- handoff:session-rules:begin -->"
_RULES_END = "<!-- handoff:session-rules:end -->"


def _rule_tag(line: str) -> str | None:
    for tag, kind in _RULE_TAGS:
        if line.startswith(f"- {tag} "):
            return kind
    return None


def _text_units(text: str) -> list[list[str]]:
    """줄을 단위로 묶는다 — 목록 항목은 들여쓴 뒤따름 줄과 한 단위, 나머지는 한 줄씩.

    줄바꿈으로 다시 이으면 원문과 바이트까지 같다(줄끝 CR 도 줄에 남는다).
    """
    units: list[list[str]] = []
    for line in text.split("\n"):
        if (units and units[-1][0].startswith("- ") and line[:1] in (" ", "\t")
                and line.strip()):
            units[-1].append(line)
        else:
            units.append([line])
    return units


def _unit_text(unit: list[str]) -> str:
    return "\n".join(line.rstrip("\r") for line in unit)


def _constraint_sections(text: str) -> list[list[list[str]]]:
    """단위를 절로 묶는다 — `## ` 머리에서 다음 머리나 `---` 줄(포함)까지. 머리 앞은 첫 절."""
    sections: list[list[list[str]]] = [[]]
    for unit in _text_units(text):
        line = unit[0].rstrip("\r")
        if line.startswith("## ") and sections[-1]:
            sections.append([])
        sections[-1].append(unit)
        if line.strip() == "---" and len(sections[-1]) > 1 \
                and sections[-1][0][0].startswith("## "):
            sections.append([])
    return sections


#: 관리지침 §0 절의 머리. 생성본의 원천은 이 절 안의 규칙뿐이다(R14-H1 S5 · RG1-F3).
_SECTION0_HEADING = "## 0."


def _tagged_rule_units(units: list[list[str]]) -> list[str]:
    return [_unit_text(unit) for unit in units if _rule_tag(unit[0]) == "all"]


def session_rule_units(constraints: str) -> list[str]:
    """정본 **§0 절 안에서** 「모든 세션」 표시가 달린 규칙을 나온 순서대로(줄끝 CR 은 뗀다).

    §0 밖(임시 규율·등재 항목 — 토픽 범위든 전역이든)의 줄은 표시 문자열을 품어도 고르지
    않는다. 등재 항목은 그 범위의 재개 지시에만 실려야 하고, 생성본은 범위를 모른다.
    """
    return [rule for section in _constraint_sections(constraints)
            if section and section[0][0].rstrip("\r").startswith(_SECTION0_HEADING)
            for rule in _tagged_rule_units(section)]


def _managed_block(text: str) -> str | None:
    start = text.find(_RULES_BEGIN)
    end = text.find(_RULES_END, start + 1) if start != -1 else -1
    if start == -1 or end == -1:
        return None
    return text[start + len(_RULES_BEGIN):end]


def managed_rule_units(text: str) -> list[str]:
    """생성본 파일의 관리 절에 든 「모든 세션」 규칙. 관리 절이 없으면 빈 목록."""
    block = _managed_block(text)
    return _tagged_rule_units(_text_units(block)) if block is not None else []


def render_session_rules_file(existing: str | None, units: list[str]) -> str:
    """생성본 파일 전체. 관리 절만 다시 만들고 그 밖의 글은 그대로 둔다.

    머리 문구의 언어는 정본 표시의 언어를 따른다 — 저장 언어를 따르면 저장하는 세션마다
    생성본이 바뀐다.
    """
    lang = "en" if units and all(u.startswith("- [all sessions]") for u in units) else "ko"
    block = "\n".join([_RULES_BEGIN, messages.msg("session_rules_header", lang), "",
                       *units, _RULES_END])
    if not existing:
        return block + "\n"
    current_block = _managed_block(existing)
    if current_block is not None:
        start = existing.find(_RULES_BEGIN)
        end = start + len(_RULES_BEGIN) + len(current_block) + len(_RULES_END)
        return existing[:start] + block + existing[end:]
    return existing.rstrip("\n") + "\n\n" + block + "\n"


def _sync_session_rules(root: str) -> list[str]:
    """정본 §0 의 「모든 세션」 규칙으로 생성본을 맞춘다. 바뀐 파일 이름만 돌려준다.

    §0 에 표시가 하나도 없고 관리 절도 없는 파일은 만들지 않는다 — 표시를 다는 것이 이 기능을
    켜는 일이다. 줄끝은 기존 파일의 것을 따른다.
    """
    path = _active_constraints_path(root)
    if not path.exists():
        return []
    text = path.read_bytes().decode("utf-8")
    # 낙서장을 켠 프로젝트에서는 이 파일이 「모든 세션」 규칙의 정본이 될 수 없다 — 비워진 뒤
    # 돌리면 관리 절이 빈 목록으로 덮인다(R16-H3 T7). 생성본은 그대로 둔다.
    if _scratchpad_topics(text) is not None:
        return []
    units = session_rule_units(text)
    written: list[str] = []
    for name in _SESSION_RULE_FILES:
        target = Path(root) / name
        raw = target.read_bytes().decode("utf-8") if target.exists() else None
        crlf = raw is not None and "\r\n" in raw
        existing = raw.replace("\r\n", "\n") if raw is not None else None
        if not units and (existing is None or _managed_block(existing) is None):
            continue
        updated = render_session_rules_file(existing, units)
        if updated == existing:
            continue
        atomicio.atomic_write_bytes(
            str(target), (updated.replace("\n", "\r\n") if crlf else updated).encode("utf-8"))
        written.append(name)
    return written


def cmd_session_rules(cwd: str, root: str | None = None) -> dict:
    """생성본(CLAUDE.md·AGENTS.md)을 정본에 맞춘다. 저장도 같은 함수를 부른다."""
    resolved = repo.resolve_root(cwd, root)
    skipped = _scratchpad_topics(_read_constraints(resolved)) is not None
    return _result("session-rules", resolved, repo.project_name(resolved),
                   repo.read_project_id(resolved), [],
                   {"written": _sync_session_rules(resolved),
                    **({"skipped": "scratchpad"} if skipped else {})})


def _loaded_session_rules(root: str) -> set[str]:
    """두 시작 컨텍스트 파일 **모두**의 관리 절에 든 「모든 세션」 규칙.

    한쪽에만 있으면 다른 호스트의 세션에는 실리지 않으므로 재개 지시에서 빼지 않는다.
    """
    loaded: set[str] | None = None
    for name in _SESSION_RULE_FILES:
        target = Path(root) / name
        try:
            units = set(managed_rule_units(target.read_bytes().decode("utf-8")))
        except (OSError, UnicodeError):
            units = set()
        loaded = units if loaded is None else loaded & units
    return loaded or set()


def _constraints_for_resume(text: str, topic: str, chair: bool, loaded: set[str]) -> str:
    """ACTIVE-CONSTRAINTS.md 에서 이 재개에 해당하는 것만 남긴다(R14-H1 S1·S5).

    - 다른 토픽 범위로 등재된 항목(「범위: 토픽 X」 표식)은 뺀다.
    - `[통솔 전용]` 규칙은 작업 식별자가 `chair` 인 재개에만 남긴다.
    - `[모든 세션]` 규칙은 시작 컨텍스트 파일 둘 다에 이미 있으면 뺀다 — 한 세션의
      시작 컨텍스트에 같은 규칙이 두 번 실리지 않게.
    - 표시 규칙을 빼서 목록 항목이 하나도 안 남은 절은 머리째 뺀다.

    뺄 것이 없으면 원문과 바이트까지 같다. 규칙 문장은 고치지 않는다.
    """
    topic_key = f"topic:{topic.replace('`', '')}"

    def drop(unit: list[str]) -> bool:
        if unit[0].startswith("- "):
            for line in unit[1:]:
                if _SOURCE_LINE_RE.match(line):
                    key = _entry_scope_key(line)
                    if key != "global" and key != topic_key:
                        return True
        tag = _rule_tag(unit[0])
        if tag == "chair":
            return not chair
        if tag == "all":
            return _unit_text(unit) in loaded
        return False

    # 절 단위로 본다: `## ` 머리에서 다음 머리나 `---` 줄(포함)까지.
    sections = _constraint_sections(text)

    out: list[list[str]] = []
    collapsing = False  # 방금 뺀 자리 뒤의 빈 줄이 앞 빈 줄과 겹치면 하나만 남긴다
    for section in sections:
        kept: list[list[str]] = []
        removed_tagged = False
        for unit in section:
            if drop(unit):
                removed_tagged = removed_tagged or _rule_tag(unit[0]) is not None
                collapsing = True
                continue
            blank = not unit[0].strip()
            last = kept[-1] if kept else (out[-1] if out else None)
            if blank and collapsing and last is not None and not last[0].strip():
                continue
            if not blank:
                collapsing = False
            kept.append(unit)
        is_heading = bool(section) and section[0][0].startswith("## ")
        if removed_tagged and is_heading and not any(u[0].startswith("- ") for u in kept):
            collapsing = True   # 머리째 뺀다 — 빈 §0 머리만 남지 않게
            continue
        out.extend(kept)
    return "\n".join(line for unit in out for line in unit)


def _quote_spans(lines: list[str], indent: str) -> tuple[list[tuple[str, list[str]]], int]:
    """앞에서부터 출처 경계 줄(`detail.QUOTE_MARK`)로 나뉜 인용 조각과 읽은 줄 수.

    첫 줄이 경계 줄이 아니면 조각이 없다(경계 없는 옛 본문). 조각 줄은 `indent` 를 뗀
    `> …` 꼴로 낸다 — 규율(두 칸 들여씀)과 다음 행동(들여쓰지 않음)의 같은 원문이 같게 보인다.
    """
    spans: list[tuple[str, list[str]]] = []
    i = 0
    while i < len(lines):
        uid = detail.quote_mark_uid(lines[i], indent)
        if uid is not None:
            spans.append((uid, []))
        elif spans and lines[i].startswith(indent + ">"):
            spans[-1][1].append(lines[i][len(indent):])
        else:
            break
        i += 1
    return spans, i


def _authority_quotes(items: list[tuple[str, str]], exact_block: str,
                      exact_uids: list[str], lang: str) -> tuple[list[str], str]:
    """권한 블록에서 **같은 발화**(UID 와 원문이 둘 다 같은 것)의 원문을 한 번만 싣는다.

    R14-H1 S6. 저장이 남긴 **출처 경계로만** 가른다 — 경계 없이 이어 붙인 글을 판독으로
    가르지 않는다. 저장된 본문은 고치지 않고 재개 화면에서만 가린다(상시 규율은 항목별로
    승계·폐기되므로 본문에 「위와 같다」를 굳히면 가리킨 항목이 죽을 때 원문이 사라진다).

    - 다음 행동의 근거 원문은 **늘 그대로** 싣는다. 같은 발화를 인용한 규율이 그쪽을 가리킨다.
    - 규율끼리는 먼저 나온 항목이 원문을 갖고 뒤 항목이 그 항목을 가리킨다.
    - UID 가 같아도 원문이 다르면(승계 규율의 UID 충돌) 각자 제 원문을 가진다.
    - 경계가 없는 항목·다음 행동(R14-H1 전에 저장된 본문과 그 승계 항목)은 글 그대로 싣고,
      원문을 갖는 쪽도 가리키는 쪽도 되지 않는다 — R14-H1 전과 같은 출력이다.

    반환은 (규율 항목 글들, 다음 행동 절 글)이다. 경계를 읽어 가른 항목·절에서는 경계 줄을
    남기지 않는다. 경계가 어긋난 글(해석 줄 뒤의 경계 줄, 다음 행동 출처에 없는 UID 의 경계 —
    CLI 는 이렇게 쓰지 않으므로 손으로 고친 본문)은 가르지 않고 경계 줄째 그대로 싣는다.
    """
    holders: dict[tuple[str, tuple[str, ...]], str | None] = {}
    exact_lines = exact_block.split("\n")
    start = len(exact_lines)
    while start and (exact_lines[start - 1].startswith(">")
                     or detail.quote_mark_uid(exact_lines[start - 1]) is not None):
        start -= 1
    exact_spans, read = _quote_spans(exact_lines[start:], "")
    # 경계는 다음 행동의 출처(frontmatter `exact_source_uids`)가 있을 때만 믿는다 — 출처 없는
    # 산문이 경계 꼴 줄을 품어도 원문을 갖는 자리가 되지 않는다.
    if (exact_spans and start + read == len(exact_lines)
            and all(uid in exact_uids for uid, _ in exact_spans)):
        # 다음 행동 안에서도 같은 발화는 한 번이다 — 출처에 같은 UID 가 두 번 와도(RG1-F2).
        quoted: list[str] = []
        for uid, quote in exact_spans:
            if (uid, tuple(quote)) not in holders:
                holders[(uid, tuple(quote))] = None
                quoted.extend(quote)
        exact_text = "\n".join(exact_lines[:start] + quoted)
    else:
        exact_text = exact_block

    out: list[str] = []
    for item_id, text in items:
        lines = text.split("\n")
        spans, read = _quote_spans(lines[1:], "  ")
        rest = lines[1 + read:]
        if not spans or any(detail.quote_mark_uid(line, "  ") is not None for line in rest):
            out.append(text)
            continue
        body: list[str] = []
        for uid, quote in spans:
            key = (uid, tuple(quote))
            if key not in holders:
                if item_id:
                    holders[key] = item_id
                body.extend(f"  {line}" for line in quote)
                continue
            holder = holders[key]
            body.append(messages.msg("resume_quote_shared_exact", lang, uid=uid)
                        if holder is None else
                        messages.msg("resume_quote_shared_standing", lang, uid=uid,
                                     holder=holder))
        out.append("\n".join([lines[0], *body, *rest]))
    return out, exact_text


def _json_list(value) -> list[str]:
    try:
        parsed = json.loads(value) if isinstance(value, str) else value
    except ValueError:
        return []
    return [str(v) for v in parsed] if isinstance(parsed, list) else []


#: 재개 출력 예산 상한 — 62 KiB(63,488 B, Windows stdout CRLF 기준, R18 F1 확정).
_RESUME_BUDGET_BYTES = 63488


def _budget_resume_dialogue(text: str, lang: str) -> str:
    """62 KiB(63,488바이트)를 넘으면 오래된 조수, 그다음 다른 세션을 뺀다. 필수·사용자 원문·원칙 후보는 보존한다."""
    start = '[' + messages.msg('resume_source_dialogue', lang) + ']'
    end = messages.msg('resume_block_observation', lang)
    def size(value):
        # Windows stdout의 CRLF와 print가 덧붙이는 끝 줄바꿈을 포함한다.
        return len(value.encode('utf-8')) + value.count('\n') + 2
    if size(text) <= _RESUME_BUDGET_BYTES:
        return text
    warning = messages.msg('resume_budget_exceeded', lang) + '\n'
    all_lines = text.splitlines(keepends=True)
    history = messages.msg('resume_block_history', lang)
    histories = [i for i, line in enumerate(all_lines) if line.rstrip('\r\n') == history]
    ends = [i for i, line in enumerate(all_lines) if line.rstrip('\r\n') == end]
    if len(histories) != 1 or len(ends) != 1 or histories[0] >= ends[0]:
        return messages.msg('resume_budget_boundary_unknown', lang) + '\n' + text
    starts = [i for i in range(histories[0] + 1, ends[0]) if all_lines[i].rstrip('\r\n') == start]
    if not starts:
        # 블록 3~4 경계는 정상이나 대화 꼬리가 아예 없어 줄일 대상이 없으므로 필수 내용 초과 경고다.
        return warning + text
    position = starts[-1]
    head = ''.join(all_lines[:position])
    middle = ''.join(all_lines[position + 1:ends[0]])
    rest = ''.join(all_lines[ends[0] + 1:])
    start += '\n'
    end += '\n'
    lines = middle.splitlines(keepends=True)
    removed = 0
    def notice_for(count):
        return '\n' + messages.msg('resume_budget_omitted', lang, count=count) + '\n'
    for target in (detail.DIALOGUE_ASSISTANT_LIMIT, detail.DIALOGUE_PEER_FIRST_LINE):
        i = 0
        while i < len(lines):
            if removed and size(head + start + notice_for(removed) + ''.join(lines) + end + rest) <= _RESUME_BUDGET_BYTES:
                break
            label = lines[i].rstrip('\r\n')
            if detail._dialogue_label_limit(label) != target:
                i += 1
                continue
            j = i + 1
            while j < len(lines) and lines[j].startswith('>'):
                j += 1
            if j == i + 1:
                i += 1
                continue
            if j < len(lines) and detail._truncated_total(lines[j].rstrip('\r\n')) is not None:
                j += 1
            if j < len(lines) and lines[j].strip() == '':
                j += 1
            del lines[i:j]
            removed += 1
    if removed:
        lines.insert(0, notice_for(removed))
    result = head + start + ''.join(lines) + end + rest
    return warning + result if size(result) > _RESUME_BUDGET_BYTES else result


def cmd_resume(cwd: str, topic: str, root: str | None = None) -> dict:
    resolved = repo.resolve_root(cwd, root)
    name = repo.project_name(resolved)
    topic = topics.normalize_topic(topic)
    tdir = detail.topic_dir(resolved, topic)
    warnings: list[str] = []
    lang = messages.resolve_lang(None)  # resume 은 payload 가 없음 → env/locale 체인.

    target = detail.read_latest_target(tdir)
    if target is None and not (tdir / "LATEST.md").exists():
        return _result("resume", resolved, name, repo.read_project_id(resolved),
                       [messages.msg("warn_no_handoff_for_topic", lang, topic=topic)],
                       {"found": False})

    if target and not (tdir / target).exists():
        warnings.append(messages.msg("warn_broken_handoff", lang, target=target))
        return _result("resume", resolved, name, repo.read_project_id(resolved),
                       warnings, {"found": True, "broken": True})

    orphan = detail.detect_orphan(tdir, target, lang)
    if orphan:
        warnings.append(orphan)

    body_path = (tdir / target) if target else (tdir / "LATEST.md")
    text = body_path.read_text(encoding="utf-8")
    front, body = detail.parse_frontmatter(text)

    # 지시문 언어는 **저장 언어**를 따른다. R7 로 지시문이 재개 시점에 생성되면서, 이걸
    # 안 하면 재개 머신의 env/OS 로케일이 언어를 다시 정해 저장 언어와 갈린다(실측:
    # en 저장 → ko 환경 재개 시 프롬프트는 영어, 지시는 한국어). 옛 파일엔 lang 이 없으므로
    # 그때만 언어체인으로 폴백한다.
    saved_lang = front.get("lang")
    if saved_lang and saved_lang != "null":
        lang = messages.resolve_lang(saved_lang)

    # git_drift는 기존 소비자를 위해 그대로 유지한다. v6의 세부 관계는 별도 필드다.
    drift = None
    git = repo.git_meta(resolved)
    if git["is_git"] and front.get("git_commit") and front["git_commit"] != "null":
        saved_commit = front.get("git_commit") or ""
        cur_commit = git["commit"] or ""
        # 라이브 레거시는 short SHA 를 기록했다 — prefix 일치면 같은 커밋으로 본다
        # (그렇지 않으면 short vs full 이 항상 drift 로 오발).
        commit_same = bool(saved_commit) and bool(cur_commit) and (
            cur_commit.startswith(saved_commit) or saved_commit.startswith(cur_commit)
        )
        if not commit_same or front.get("git_branch") != git["branch"]:
            drift = {
                "saved_branch": front.get("git_branch"),
                "saved_commit": front.get("git_commit"),
                "saved_dirty": front.get("git_dirty"),
                "current_branch": git["branch"],
                "current_commit": git["commit"],
            }
            warnings.append(messages.msg("warn_git_drift", lang))

    format_generation = _body_contract_generation(front)
    live_relation = _live_relation(front, git)
    live_paths = _live_changed_paths(resolved, git)
    # JSON 계약은 바꾸지 않는다(§4-b) — 알 수 없음도 빈 배열이다. 화면만 가른다.
    live_changed_paths = live_paths if live_paths is not None else []
    unknown_fields = (["exact_source_uids", "exact_target_paths", "current_scope",
                       "open_status", "blocker_release_evidence", "verification_as_of"]
                      if format_generation == "legacy" else [])

    trust_reasons: list[str] = []
    if str(front.get("schema_demoted", "")).lower() == "true":
        trust_reasons.append("schema_demoted")
    # `writer_session` 만 보면 안 된다 — 호스트가 세션 값을 주면 전사를 못 찾아 대장이
    # 없어도 그 값이 찬다(R9-H2 S2). 그런 저장본은 대장 절에 **못 찾음 문구**를 싣는다.
    # 표가 없다는 것으로 가르지 않는다 — 델타 구간에 새 발화가 0건인 정상 저장도 표가 없다.
    ledger_block = detail.extract_section_block(body, "Utterance Ledger")
    if (not front.get("writer_session") or front.get("writer_session") == "null"
            or _is_placeholder(ledger_block, "ledger_transcript_unavailable")):
        trust_reasons.append("utterance_ledger_absent")
    if format_generation == "unsupported":
        trust_reasons.append("body_contract_unsupported")
    if orphan:
        trust_reasons.append("orphan_or_stale_latest")
    trust_markers: list[str] = []
    if trust_reasons:
        trust_markers.append(messages.msg("resume_incomplete_marker", lang,
                                          reasons=", ".join(trust_reasons)))
    if live_relation != "same":
        saved_git = f"{front.get('git_branch')} / {front.get('git_commit')}"
        # 확인된 0건은 빈 목록을 「위 목록」으로 가리키지 않고, 알 수 없음은 0개로 단정하지
        # 않는다(R14-H1 S4 · v0.5.5 리뷰 F1·F2).
        paths_note = (messages.msg("resume_marker_paths_unknown", lang) if live_paths is None
                      else messages.msg("resume_marker_paths_listed", lang,
                                        count=len(live_paths)) if live_paths
                      else messages.msg("resume_marker_paths_zero", lang))
        trust_markers.append(messages.msg("resume_code_moved_marker", lang,
                                          relation=live_relation, paths_note=paths_note,
                                          saved_git=saved_git))

    prev_chain = []
    prev = front.get("prev")
    hops = 0
    while prev and prev != "null" and hops < 2 and (tdir / prev).exists():
        prev_chain.append(prev)
        ptext = (tdir / prev).read_text(encoding="utf-8")
        pfront, _ = detail.parse_frontmatter(ptext)
        prev = pfront.get("prev")
        hops += 1

    work_id = _front_value(front, "work_id") or ""
    constraints_path = _active_constraints_path(resolved)
    active_constraints = (constraints_path.read_text(encoding="utf-8")
                          if constraints_path.exists() else "")
    # 선언은 범위로 거르기 **전** 글에서 읽는다 — 거르기는 항목 단위라 주석 줄의 운명을 정하지 않는다.
    must_read_parts = _must_read_parts(active_constraints, topic, resolved, lang)
    must_read = [(label, text) for label, text, _ in must_read_parts]
    # 필독 원칙 문서가 실제로 실린 재개만 결정 목록·가리킴 규율을 줄인다(R16-H3 S1·S3·S4, A안).
    principles_loaded = any(is_doc for _, _, is_doc in must_read_parts)
    # 낙서장을 켠 프로젝트는 이 파일을 어느 토픽 재개에도 싣지 않는다(R16-H3 T8). 필독 선언은
    # 위에서 이미 읽었다.
    if _scratchpad_topics(active_constraints) is not None:
        active_constraints = ""
    if active_constraints:
        active_constraints = _constraints_for_resume(
            active_constraints, topic, work_id.strip() == "chair",
            _loaded_session_rules(resolved))
    standing_demoted = _standing_demoted(front)
    standing_items, exact_block = _authority_quotes(
        [] if standing_demoted else _split_rendered_items(
            detail.extract_section_block(body, "Standing Directives")),
        detail.extract_section_block(body, "Exact Next Step"),
        _json_list(front.get("exact_source_uids")), lang)
    if principles_loaded and not standing_demoted:
        standing_items, pointers = _drop_standing_pointers(standing_items)
        if pointers:
            standing_items.append(messages.msg("resume_standing_pointers_omitted", lang,
                                               count=pointers))
        # 해석(비권위) 줄은 필독 원칙이 실린 재개에서만 뺀다 — 사용자 원문이 권한이고 해석은 저장한
        # 모델의 말이다(R18 S2). 저장본 `Standing Directives` 에는 그대로 있다.
        standing_items, readings = _drop_standing_readings(standing_items)
        if readings:
            standing_items.append(messages.msg("resume_standing_readings_omitted", lang,
                                               count=readings, detail_path=_rel(resolved, body_path)))
    standing_block = "" if standing_demoted else "\n".join(standing_items)
    intent_block = detail.extract_section_block(body, "Intent And Purpose")
    recap_block = detail.extract_section_block(body, "Session Recap")
    # 꼬리 상한은 여기서만 적용한다 — 저장본 본문은 원문 그대로다(R14-H1 S2).
    dialogue_block = detail.cap_dialogue_block(
        detail.extract_section_block(body, "Recent Dialogue"), lang)
    verification_block = detail.extract_section_block(body, "Verification")
    # LATEST 본문만 보면 델타 저장에서 누적이 사라진다 — 체인을 거슬러 모은다.
    decisions_block = _render_decisions(_decision_projection(resolved, topic), lang,
                                        counted=principles_loaded)
    open_block = detail.extract_section_block(body, "Open")
    blockers_block = detail.extract_section_block(body, "Blockers And Questions")
    saved_git = (f"{front.get('git_branch')} / {front.get('git_commit')} / "
                 f"dirty={front.get('git_dirty')}")

    saved_exclusions = detail.parse_standing_exclusions(front)
    result = _result("resume", resolved, name, repo.read_project_id(resolved), warnings, {
        "found": True,
        "broken": False,
        "detail_path": _rel(resolved, body_path),
        **({"standing_exclusions": saved_exclusions} if saved_exclusions else {}),
        "status": front.get("status"),
        "git_drift": drift,
        "format_generation": format_generation,
        "live_relation": live_relation,
        # v5 reader consumers used this name; v6의 설명은 live relation으로 바뀌었어도
        # 기계값 집합은 같으므로 별칭을 함께 유지한다.
        "state_relation": live_relation,
        "live_changed_paths": live_changed_paths,
        "unknown_fields": unknown_fields,
        "prev_chain": prev_chain,
        "body": body,
        # scope_guard 는 기존 필드 계약이라 유지한다(옛 어댑터·타 벤더 호환).
        # resume_directives 가 이를 포함한 전체 지시문이며, 어댑터는 이쪽을 출력한다.
        "scope_guard": messages.msg("resume_scope_guard", lang, project_name=name, topic=topic),
        "work_id": _front_value(front, "work_id"),
        "resume_directives": resume_directives(
            name, topic, lang, project_root=resolved,
            work_id=work_id,
            standing_block=standing_block,
            active_constraints=active_constraints, intent_block=intent_block,
            exact_block=exact_block, recap_block=recap_block,
            dialogue_block=dialogue_block, verification_block=verification_block,
            decisions_block=decisions_block, open_block=open_block,
            blockers_block=blockers_block,
            detail_path=_rel(resolved, body_path), saved_git=saved_git,
            state_relation=live_relation, live_changed_paths=live_paths,
            trust_markers=trust_markers, constraint_paths=_constraint_paths(active_constraints),
            must_read=must_read, first_steps=_first_steps(tdir, resolved, lang),
            principle_items=[principles.without_before_lines(text)
                             for _, text in principles.open_items(body)],
            ledger_candidates=_ledger_candidates(resolved, lang),
            decisions_counted=principles_loaded),
    })
    result["resume_directives"] = _budget_resume_dialogue(result["resume_directives"], lang)
    return result


def cmd_archive(cwd: str, topic: str, root: str | None = None) -> dict:
    resolved = repo.resolve_root(cwd, root)
    name = repo.project_name(resolved)
    topic = topics.normalize_topic(topic)
    lang = messages.resolve_lang(None)  # archive 는 payload 가 없음 → env/locale 체인.
    src = detail.topic_dir(resolved, topic)
    dst = detail.topic_dir(resolved, topic, archived=True)
    if not src.is_dir():
        return _result("archive", resolved, name, repo.read_project_id(resolved),
                       [messages.msg("warn_topic_not_active", lang, topic=topic)],
                       {"moved": False})
    if dst.exists():
        return _result("archive", resolved, name, repo.read_project_id(resolved),
                       [messages.msg("warn_archive_exists", lang, topic=topic)],
                       {"moved": False})
    dst.parent.mkdir(parents=True, exist_ok=True)
    # 디렉토리 이동(같은 볼륨). os.rename 은 dst 부재 시 디렉토리도 단위 이동.
    os.rename(str(src), str(dst))
    detail.regenerate_index(resolved, lang)
    return _result("archive", resolved, name, repo.read_project_id(resolved), [],
                   {"moved": True, "from": _rel(resolved, src), "to": _rel(resolved, dst)})


def _rel(root: str, path) -> str:
    try:
        return str(Path(path).resolve().relative_to(Path(root).resolve())).replace("\\", "/")
    except ValueError:
        return str(path)


def _result(command: str, root: str, name: str, project_id: str | None,
            warnings: list[str], extra: dict) -> dict:
    out = {
        "ok": True,
        "command": command,
        "project_root": root,
        "project_name": name,
        "project_id": project_id,
        "warnings": warnings,
    }
    out.update(extra)
    return out
