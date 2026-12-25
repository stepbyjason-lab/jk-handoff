"""사용자 언어 출력 — ko/en 메시지 테이블 + 언어 해석 체인.

체인: `payload.lang` > env `HANDOFF_LANG` > OS locale(`ko*`/`Korean*` → ko) > `en`.
저장 포맷 정체성(frontmatter 키·섹션 헤딩 13개·파일명 규칙)은 언어 무관 불변이다 —
번역 대상은 기본값(placeholder)·report·resume_prompt·경고·인덱스 장식 텍스트뿐이다.

**언어중립 파싱 지원**: `BLOCKER_DEFAULTS`(ko+en 전부의 "블로커 없음" 계열 상수집합)를
공개해, detail._read_topic_summary 가 어떤 언어로 저장된 본문이든 기본값-플레이스홀더를
정확히 빈 값 처리하도록 한다.
"""

from __future__ import annotations

import locale
import os

__all__ = [
    "resolve_lang",
    "msg",
    "BLOCKER_DEFAULTS",
    "GROUP_HEADINGS",
]

_SUPPORTED = ("ko", "en")


def resolve_lang(payload_lang: str | None) -> str:
    """언어 체인: payload > env HANDOFF_LANG > OS locale > en.

    OS locale 매핑: `ko` 로 시작하거나(`ko_KR`, `ko-KR`) `Korean` 으로 시작하면
    (Windows `Korean_Korea.949` 형태 포함) 'ko'. 그 외 전부 'en'. 알 수 없는
    값(payload/env 포함)은 무조건 'en' 으로 폴백한다 — 지원 언어 외 값을 그대로
    통과시키지 않는다.
    """
    for candidate in (payload_lang, os.environ.get("HANDOFF_LANG")):
        if candidate:
            normalized = candidate.strip().lower()
            if normalized in _SUPPORTED:
                return normalized
            # 지원 목록 밖이면 이 단계는 무시하고 체인의 다음 단계로 넘어간다
            # (완전 미인식 값이라도 즉시 en 으로 확정하지 않고 계속 체인을 탄다는
            # 뜻은 아니다 — payload/env 가 명시값을 줬는데 오탈자면 en 이 안전한
            # 기본값이므로 여기서 en 확정).
            return "en"

    loc = _detect_os_locale()
    if loc and (loc.lower().startswith("ko") or loc.startswith("Korean")):
        return "ko"
    return "en"


def _detect_os_locale() -> str | None:
    """OS locale 문자열을 얻는다. Windows 는 `Korean_Korea` 형태를 돌려준다."""
    try:
        lang, _ = locale.getlocale()
    except (ValueError, TypeError):
        lang = None
    if lang:
        return lang
    for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
        value = os.environ.get(var)
        if value:
            return value
    return None


#: 지원 언어. 파싱측은 **어떤 언어로 저장된 본문이든** 인식해야 하므로 전 언어를 훑는다
#: (`BLOCKER_DEFAULTS` 가 같은 이유로 상수집합이다).
SUPPORTED_LANGS = ("ko", "en")


def msg(key: str, lang: str, **kwargs) -> str:
    """메시지 테이블에서 `key` 를 `lang` 으로 조회, 포맷 인자 적용."""
    table = _MESSAGES.get(lang) or _MESSAGES["en"]
    template = table.get(key) or _MESSAGES["en"].get(key, key)
    return template.format(**kwargs) if kwargs else template


# --- 본문 섹션 기본값(placeholder) ---
# 저장 시 lang 에 맞는 값 하나만 쓰이지만, 파싱측(detail._read_topic_summary) 은
# 어떤 언어로 저장된 본문이든 인식해야 하므로 두 언어 전부를 상수집합으로 노출한다.

BLOCKER_DEFAULTS = frozenset({
    "현재 블로커 없음.",
    "No blockers.",
})

#: 원칙 후보를 거르는 기준(R17-H3). 저장 안내와 재개 안내가 같은 글을 쓴다 — 갈라지면
#: 저장이 올린 것을 재개가 다른 잣대로 거른다.
_PRINCIPLE_TEST_KO = (
    "① 사용자가 그 상황에서 왜 그렇게 판단했는지 **원인**을 찾는다. ② 원인이 같은 발화는 후보 하나로 합친다. "
    "③ 문장은 발화를 다듬은 것이 아니라 「어떤 상황이면 어떻게 행동한다」로 쓴다. ④ 그 일에만 걸리는 지시·지적과, "
    "사용량·그 주 할 일에 따라 바뀌는 것(벤더 배정·가동 범위·절약·한시 예외)은 뺀다. ⑤ 이미 있는 원칙(재개 출력의 필독, "
    "프로젝트 규칙·원칙 문서. 분야 원칙이 경로로만 실렸으면 관련된 것을 연다)과 견주어 뜻이 이미 있으면 문장이 달라도 뺀다. ⑥ 여러 개가 남으면 발화를 옮긴 것이 아닌지 "
    "다시 본다. "
)
_PRINCIPLE_TEST_EN = (
    "(1) Find the **cause**: why the user judged that way in that situation. (2) Merge utterances with the same cause into one "
    "candidate. (3) Write it as \"in such a situation, act this way\", not as a polished utterance. (4) Drop instructions and "
    "corrections that apply to that task only, and anything that changes with usage or this week's work (vendor assignment, "
    "what is running, saving mode, temporary exceptions). (5) Compare with the principles that already exist (the must-read in "
    "the resume output, the project's rules and principles documents; if a field-specific one is given only as a path, open the relevant ones) and drop it if the meaning is already there, even in "
    "different words. (6) If several are left, check again that you are not just copying utterances. "
)

GROUP_HEADINGS = {
    "ko": {
        "active": "## 진행 중",
        "waiting": "## 대기",
        "watching": "## 관망",
    },
    "en": {
        "active": "## In Progress",
        "waiting": "## Waiting",
        "watching": "## Watching",
    },
}

_MESSAGES: dict[str, dict[str, str]] = {
    "ko": {
        # detail.assemble_body 기본값
        "intent_default": "- 시작: (이 세션의 의도·목적 미기록)",
        "intent_note": (
            "> 세션이 무엇을 하려던 것인가. 중간에 바뀌었으면 전부 순서대로 — 마지막 것만 "
            "남기면 「왜 여기까지 왔나」가 사라진다. 아래 ## Utterance Ledger 를 먼저 채우고, "
            "그중 「지금 뭐 하는 중이야」의 답을 바꾼 것만 골라 적는다. 안 바뀐 세션이면 "
            "전환을 비운다 — 없는 전환을 만들지 말 것."
        ),
        "warn_schema_rejected": (
            "스키마 위반 {count}건 — 저장하지 않았다. 지적된 항목만 고쳐 "
            "쪼개 1회 재제출하라. 그래도 걸리면 force_schema 로 강등 저장된다."
        ),
        "warn_schema_demoted": (
            "⚠ 강등 저장: 스키마 위반 {count}건이 남은 채 기록됐다. "
            "frontmatter 의 schema_problems 를 보라."
        ),
        "warn_transcript_not_found": (
            "발화 대장 실패: 세션 {session_id} 의 트랜스크립트를 못 찾았다. "
            "빈 대장을 쓰면 「전수 처분」이 거짓이 되므로 진행하지 않는다 — "
            "`--transcript <경로>` 로 직접 주거나 호스트 경로 규칙을 갱신하라."
        ),
        # R9-H2 S3 — 넘어온 값과 실제로 쓴 값을 **함께** 싣는다.
        "warn_session_overridden": (
            "세션 값 어긋남: 넘어온 세션 값 `{passed}` 이 이 세션의 `{env}`(`{used}`)와 "
            "다르다. 넘어온 값은 쓰지 않았다 — 대장과 저장본의 `writer_session` 은 "
            "`{used}` 로 정했다."
        ),
        # 경계 ② — 저장은 막지 않되 **시도한 경로를 산출에 남긴다.**
        # 거부 결과에도 실린다 — 「저장했다」고 쓰지 않는다(저장 여부는 따로 온다).
        "warn_save_transcript_not_found": (
            "발화 대장 없음: 세션 {session_id} 의 트랜스크립트를 못 찾아 대장 검사를 할 수 "
            "없다. 「세션 전체를 정리했다」고 쓰지 마라. 시도한 경로: {tried}"
        ),
        "warn_compact_chain_broken": (
            "대장 부분 커버리지: {after} 는 자동압축으로 갈린 뒷부분인데, 앞부분 전사를 "
            "못 찾았다(직전 메시지 {logical_parent}). 앞 구간의 발화는 이 대장에 없다 — "
            "「세션 전체를 정리했다」고 쓰지 마라. 저장본에 덮은 범위를 명시하고, 옛 전사가 "
            "남아 있으면 `--transcript <경로>` 로 직접 줘라."
        ),
        "warn_compact_chain_incomplete": (
            "대장 부분 커버리지: {after} 는 자동압축으로 갈린 뒷부분인데, 앞 구간까지 "
            "거슬러 올라가지 못했다. 앞 구간의 발화는 이 대장에 없다 — 「세션 전체를 "
            "정리했다」고 쓰지 마라. 저장본에 덮은 범위를 명시하라."
        ),
        "warn_compact_chain_unreadable": (
            "대장 부분 커버리지: {after} 의 앞 전사를 찾았으나 **읽지 못했다**(잠겼거나 "
            "권한이 없거나 손상). 앞 구간의 발화는 이 대장에 없다 — 「세션 전체를 "
            "정리했다」고 쓰지 마라. 그 파일을 읽을 수 있게 한 뒤 다시 받아라."
        ),
        # R9-H2 S5 — 전사 전체에서 입력을 하나도 읽지 못했다. 사람 발화 0건이나
        # 새 발화 0건인 델타와는 다르다.
        "warn_no_readable_input": (
            "입력 판독 없음: 전사 {transcript} 를 찾았지만 전사 전체에서 입력을 하나도 "
            "읽지 못했다. 빈 대장은 전수 처분의 증거가 아니다 — 전사 형식(`--format`·"
            "`transcript_format`)과 호스트의 입력 기록 위치를 확인하라."
        ),
        "incidents_default": "- 기록된 사고 없음. **0건은 의심 신호다** — 정말 없었는지 다시 본다.",
        "incidents_note": (
            "> **만들어 놓은 것이 의도대로 안 돌아간 것.** 코드 결함·절차 위반·잘못된 측정·"
            "거짓 보고 전부. 내가 낸 것과 남이 낸 것을 가리지 않는다. 아직 안 해본 것"
            "(Not Tried Yet)·막힌 것(Blockers)·접은 설계 선택(Failed Attempts)은 사고가 "
            "아니다. 다섯 칸을 다 채운다: **증상**(겉으로 보인 것 — 「아무것도 안 보였다」도 "
            "값이다) · **원인**(파일·함수까지) · **수명**(언제 심었고 언제 잡혔나) · "
            "**잡은 것**(자체검증/테스트/외부리뷰/사용자지적/운영중 중 하나) · **처방**. "
            "재발은 RETRIES, 해결은 RESOLVES 로 이전 사고를 가리킨다. 개수 상한 없음."
        ),
        "lessons_default": "- 이 세션에서 뽑을 교훈 없음.",
        "lessons_note": (
            "> 이 프로젝트를 몰라도 쓸모 있는 것만. 프로젝트 맥락이 필요하면 교훈이 아니라 "
            "상태다. **0건이 정상이다** — 배운 게 없는 세션이 훨씬 많다. 다섯 칸을 다 채운다: "
            "**언제**(꺼내 쓸 상황) · **무엇**(하라/하지 마라) · **왜** · "
            "**증거**(실측/추론/1회 관측) · **대신**(막았으면 대안). 개수 상한은 없다."
        ),
        "principle_note": (
            "> 사용자가 어떤 상황에서 내린 판단의 **원인**을 찾아, 같은 상황에서 어떻게 행동할지로 쓴 것이다. 아직 원칙이 "
            "아니다 — 이어받은 세션이 같은 기준으로 다시 거르고, 사용자에게 확인받은 것만 원칙 문서에 들어간다. 거르거나 "
            "답이 올 때까지 CLI 가 다음 저장본에 이어 싣는다."
        ),
        "principle_none": "- 이 세션에서 뽑은 원칙 후보 없음.",
        "principle_unjudged": "(원칙 후보를 판단하지 않은 저장이다 — `principle_candidates` 가 오지 않았다. 후보가 없다는 뜻이 아니다.)",
        "principle_unread": "(원칙 후보를 이어 싣지 못한 저장본이 있다 — {path}: {reason}. 그 파일을 다시 읽을 수 있으면 다음 저장이 후보를 되살린다.)",
        "principle_head": "- **{id}** — 출처: {uids} · user · {date} 저장",
        "principle_before": "앞 조수 말: ",
        "principle_before_cut": "앞 조수 말(원래 {total}자 중 뒤 {limit}자): …",
        "principle_before_none": "앞 조수 말: 없음",
        "principle_context": "문맥(비권위): ",
        "principle_cause": "원인(비권위): ",
        "principle_text": "원칙 문장(비권위): ",
        "principle_filtered_line": "- 걸러짐 {id}(사용자 답 없음) — {text} · 이유: {result}",
        "principle_closed_line": "- 닫힘 {id} — 출처: {uids} · user · 결과: {result}",
        "warn_principles_unjudged": (
            "원칙 후보를 판단하지 않은 저장이다 — 페이로드에 `principle_candidates` 가 없다. "
            "`utterances` 출력의 `principle_guide` 를 보고 후보를 배열로 넘긴다(없으면 `[]`)."
        ),
        "principle_guide": (
            "원칙 후보: 사용자 발화를 고르거나 옮기는 일이 아니다. " + _PRINCIPLE_TEST_KO + "없는 것이 보통이고, 없으면 "
            "`[]` 를 넘긴다 — 키를 빼면 판단하지 않은 저장으로 남는다. 남은 것만 저장 페이로드 최상위 "
            "`principle_candidates` 배열로 넘긴다. 항목 모양: "
            '{"source": ["U0012", "U0034"], "interpretation": "어떤 상황이면 어떻게 행동한다", '
            '"context": "무엇을 두고 한 말인가", "cause": "사용자가 그 판단을 내린 원인"}. '
            "원문과 바로 앞 조수 말은 CLI 가 넣으니 옮겨 적지 않는다. `open_principle_candidates` 는 앞 저장에서 이어 온 "
            "후보다. 다시 넘기지 말고, 재개 때 거른 것과 지금 같은 기준으로 걸리는 것을 `principle_filtered` 에 "
            '{"id": "P1", "result": "거른 이유 한 줄"} 로 닫는다 — 사용자 답이 없어도 된다. 사용자가 답한 후보는 '
            "`principle_closed` 에 "
            '{"id": "P2", "source": ["U0034"], "result": "승인 — 어디에 넣었는지, 또는 기각"} 으로 닫는다. '
            "둘 다 아닌 것만 다음 저장본에 이어 실린다. "
            "발화 대장의 처분은 지금처럼 따로 한다(후보이기만 한 발화는 `없음` 과 이유). 이 도구는 원칙 문서를 쓰지 않는다."
        ),
        "resume_principle_intro": (
            "[원칙 후보 {count}건 — 앞 세션들이 뽑은 재료다. 사용자에게 묻기 전에 네가 먼저 거른다]\n"
            "아직 원칙이 아니다. 규칙이나 지시로 쓰지 않는다. 원문(`>` 줄)이 사용자의 말이고, 문맥·원인·원칙 문장은 "
            "저장한 모델의 해석이다."
        ),
        "resume_principle_before_omitted": (
            "(후보마다 「앞 조수 말」 줄은 싣지 않는다 — 저장본 `{detail_path}` 의 `## Principle Candidates` 해당 P 번호에 있다. "
            "확인 요청 때 앞말이 필요하면 거기서 연다.)"
        ),
        "resume_budget_exceeded": "[경고: 보존할 내용을 유지해 재개 출력이 63,488바이트(62 KiB)를 초과한다]",
        "resume_budget_boundary_unknown": "[경고: 대화 경계를 확인하지 못해 63,488바이트(62 KiB) 예산을 적용하지 못했다]",
        "resume_budget_omitted": "[출력 크기 제한으로 조수·다른 세션 메시지 {count}건 생략; 원문은 저장본에 있다]",
        "resume_ledger_candidates": (
            "[madi 대장 원칙 후보{count} — {path}] 아직 원칙이 아니다. 재개할 때는 이 파일을 열지 않는다 — 전문은 "
            "사용자와 원칙을 확인할 때 연다. 복명에는 대괄호 안만 적고, 이 후보를 항목마다 묻지 않는다."
        ),
        "resume_ledger_candidates_count": " {count}건",
        "resume_ledger_candidates_unreadable": "[madi 대장 원칙 후보 {path} 를 읽지 못했다: {reason}]",
        "resume_ack_principles": (
            "**원칙 후보 거르기** — 위 칸을 채운 뒤, 위 5 의 원칙 후보를 그대로 묻지 말고 먼저 거른다. " + _PRINCIPLE_TEST_KO +
            "앞 저장본에서 이어 온 후보도 똑같이 거른다. 거른 후보는 번호와 이유를 한 줄로만 알리고, 이 세션을 저장할 때 "
            "`principle_filtered` 로 닫는다. **남은 것이 있을 때만** 원인 · 사용자 원문 · 원칙으로 넣을 문장을 적고 원칙으로 "
            "넣을지 사용자에게 묻는다. 이미 있는 원칙과 부딪히면 그것도 적는다. 남은 것이 없으면 묻지 않는다. 사용자가 승인한 것만 원칙 문서에 넣고, 답을 받기 전에는 "
            "원칙 문서를 고치지 않는다."
        ),
        "ledger_empty": "(발화 대장 없음 — 세션 식별자가 없어 전수 처분을 검증하지 못했다.)",
        # 세션 값은 있었는데 전사를 못 찾았거나 전부 못 읽었다 — **0건인 대장과 다른 상태다.**
        # 재개가 이 문구로 대장 없음을 가른다(R9-H2: 호스트 값이 `writer_session` 을 채우므로
        # 그 값만으로는 대장이 없었다는 것이 안 보인다). 값을 끼우지 않는다 — 재개가 문구
        # 그대로 대조한다. 시도한 경로는 저장 결과 경고에 있다.
        "ledger_transcript_unavailable": (
            "(발화 대장 없음 — 세션 값은 있었으나 전사를 찾거나 읽지 못해 전수 처분을 검증하지 "
            "못했다. 시도한 경로는 저장 결과 경고에 있다.)"
        ),
        "recap_goal_line": "> 목표: {summary}",
        "resume_standing_header": (
            "다음은 직전 세션까지 누적된 상시 규율이다 — 이 세션 전체에 그대로 적용하라. "
            "각 항목의 인용이 사용자 원문이다:"
        ),
        "session_recap_note": (
            "> **발화 → 응답/행동의 쌍**으로 쓴 산문. 사용자 쪽 전수는 위 대장이 보증하고, "
            "응답 쪽은 이 절이 채운다 — 사용자 말만 요약하면 답변이 상실된다. 덮을 범위는 "
            "아래 줄이 정한다(CLI 가 계산한다)."
        ),
        "recap_carried_uids": (
            "> **꼬리에 실린 대장 UID(JSON): {uids}.** 저장본의 대장 UID에서 이 목록을 "
            "빼면 요약 대상 UID 집합을 정확히 재구성할 수 있다."
        ),
        # **구간이 아니라 나머지다.** 꼬리가 덮는 발화가 연속이라는 보장이 없어
        # 「처음 ~ N 직전」으로 적으면 창 밖으로 밀린 발화를 쓰지 말라고 읽힌다.
        "recap_scope_bounded": (
            "> **덮을 구간(CLI 계수): 대장 {total}건 중 꼬리에 이미 원문으로 있는 {carried}건을 "
            "뺀 나머지 {covers}건.** 그 {carried}건은 아래 Recent Dialogue 에 있다 — "
            "**요약에서 다시 쓰지 마라.** 같은 구간을 두 번 실으면 후반이 이중 가중되고 "
            "전반이 두 번 밀린다. 꼬리는 「원문 참조」 한 줄로 넘기고, 지면은 나머지에 쓴다."
        ),
        "recap_scope_full": (
            "> **덮을 구간: 대장 전체.** 대화 꼬리와 겹치는 구간을 못 찾았으므로 전 구간을 요약한다."
        ),
        # 대장 전체가 꼬리 안에 들면 요약이 덮을 구간이 **없다**. 그때도 「전반·중반에
        # 쓴다」를 그대로 두면 없는 전반을 지어내게 된다 — 이 프로젝트가 「빈칸
        # boilerplate 채우기 금지」를 규율로 둘 만큼 겪은 실패다. 짧은 세션·델타에서 흔하다.
        "recap_scope_empty": (
            "> **덮을 구간 없음.** 대장이 통째로 아래 Recent Dialogue 안에 있다 — "
            "**요약을 쓰지 마라.** 원문이 이미 전부 실려 있으므로 여기 무엇을 쓰든 이중 "
            "가중이고, 없는 전반을 지어내는 자리가 된다."
        ),
        "session_recap_default": "(세션 요약 미작성)",
        "standing_note": (
            "> **다음 세션에도 참이어야 하는 규칙만.** 일회성 결정은 Decisions 에 남는다. "
            "재저장 시 CLI 가 이전 항목을 자동 승계한다 — 폐기는 REVERSES/SUPERSEDES 로만. "
            "resume 가 이 절의 원문을 재개 지시에 실어 나간다."
        ),
        "standing_default": "이 세션에서 새로 걸린 상시 규율 없음.",
        "dialogue_note": (
            "> 최근 대화 원문(도구 결과 제외) — CLI 가 트랜스크립트에서 삽입. 저장본에는 원문 "
            "전체가 있고, 재개 지시에는 사용자 발화를 그대로, 조수 응답은 상한까지·다른 세션 메시지는 "
            "첫 줄만 싣고 잘린 건 그 끝에 밝히며, 62 KiB 예산을 넘으면 오래된 조수·다른 세션부터 생략한다. "
            "요약이 아니라 육성이다. 방향과 어조는 여기서 읽는다."
        ),
        "dialogue_empty": "(대화 꼬리 없음 — 세션 식별자가 없거나 전사를 찾지 못해 추출하지 못했다.)",
        "dialogue_user_label": "사용자",
        "dialogue_assistant_label": "조수",
        "dialogue_unknown_label": "분류되지 않은 발화",
        "dialogue_peer_label": "다른 세션 — {sender}",
        "dialogue_peer_unknown_label": "다른 세션",
        "dialogue_system_label": "하네스",
        "dialogue_truncated": "(잘림 — 원래 {total}자 중 앞 {limit}자만 실었다)",
        "decision_interp_prefix": "해석(비권위): ",
        "ledger_density": (
            "> 밀도(CLI 계수): 발화 {total}건 → 담김 {placed}건 · 없음 {none_count}건({none_pct}%)"
        ),
        "done_default": "이번 세션에서 확정 완료된 것 없음 - 진행 중 또는 검토 단계.",
        "open_default": "- [ ] (다음 행동 미정)",
        "failed_attempts_default": "특별히 막힌 시도 없음.",
        "not_tried_default": "특별히 미시도 후보 없음.",
        "blockers_default": "현재 블로커 없음.",
        "decisions_default": "특기할 결정 없음.",
        "decisions_note": "> 사용자 확정 원문만. 요약·의역 금지 — Chair 판단은 ## Unapproved Proposals 로.",
        "unapproved_default": "- 미승인 제안 없음.",
        "unapproved_note": "> Chair 가 스스로 정한 것. 사용자가 승인한 적 없다 — 진행 전 확인할 것.",
        "exact_next_step_default": "(다음 세션이 수행할 단계 미정)",
        "exact_unapproved_marker": (
            "> ⚠ **이 다음 행동은 chair 가 정한 것이다 — 사용자가 지시한 적 없다.** "
            "근거 발화가 대장에 없다. 실행하기 전에 사용자에게 확인한다."
        ),
        "verification_default": "- 미검증",
        "files_touched_empty": "이번 세션에서 기록할 변경 파일 없음.",
        "git_state_not_git": "- git 저장소 아님 — git 상태 없음.",
        "git_state_note": "저장 시점 스냅샷이다. resume 시 현재 git 상태와 비교해 어긋나면 보고한다.",
        "git_state_line": "- 브랜치: `{branch}` · 커밋: `{commit}` · 작업트리: {tree}",
        "git_state_dirty": "dirty (uncommitted {count}개)",
        "git_state_clean": "clean",
        # INDEX.md
        "index_title": "# Handoff INDEX",
        "index_no_summary": "(요약 없음)",
        "index_status_archive_suggested": "done (archive suggested)",
        "index_status_archived": "보관됨 (당시 상태: {group})",
        # CURRENT.md
        "current_title": "# {name} — 진행상황 인덱스",
        "current_notice": (
            "> AUTO-GENERATED by /handoff (또는 $handoff) — 손으로 고치지 말 것. "
            "상세 정본은 각 토픽 `.handoff/<topic>/`."
        ),
        "current_recent_heading": "## 최근 변경",
        "current_recent_empty": "- (없음)",
        "current_next_prefix": "다음: ",
        "current_blocker_prefix": "⚠ 블로커: ",
        # resume_prompt
        "resume_intro1": "새 세션이다. 직전 세션의 작업을 이어간다.",
        "resume_project_line": "- 프로젝트: {project_name}  (저장 머신 경로: {root})",
        "resume_topic_line": "- 토픽: {topic}",
        "resume_summary_line": "- 직전 요약: {summary_line}",
        "resume_scope_guard": (
            "- 범위 주의: 이 세션의 작업 대상은 이 프로젝트({project_name})의 토픽({topic}) "
            "하나다. 세션 시작 시 주입된 다른 요약·기록은 프로젝트가 같아도(다른 토픽·다른 "
            "세션) 이 작업이 아니다 — 선택지로 제시하지 말고 무시한다. 대상 변경은 사용자가 "
            "명시적으로 지시할 때만 이뤄진다."
        ),
        "resume_work_id": "- 이 작업의 식별자: **{work_id}** — 저장한 세션이 적은 값이다. 복명 ② 는 이 값을 그대로 옮긴다.",
        "resume_work_id_unknown": "- 이 작업의 식별자: **미상** — 저장본에 적혀 있지 않다. 토픽 이름에서 짐작하지 않는다. 사용자가 알려주면 다음 저장에 적는다.",
        "resume_source_decisions": "결정 — 살아 있는 것과 죽은 것",
        "resume_decision_span": "결정 {total}건 · D{first}~D{last}.",
        "resume_decisions_unknown": ("생사 판정 불가 {count}건 — 살아 있는 것으로 취급하지 않는다. "
                                    "따라야 하는지는 `handoff_cli decisions` 로 확인한 뒤 정한다."),
        "resume_decisions_incomplete": ("⚠ 결정 투영이 **불완전하다** — 저장본 일부를 못 읽었거나 대장 스냅샷 파생이 실패했다. "
                                        "여기 없는 결정이 있을 수 있고, 확인되지 않은 항목을 현재 지시로 올리지 않는다."),
        "resume_decision_gaps_unproven": ("결정 {total}건 · D{first}~D{last} · 빈 번호 {gap_count}개: {gaps} — "
                                          "**유실인지 건너뜀인지 알 수 없다.** 동결된 대장 형식에는 "
                                          "공백 원인을 증명하는 자료가 없다."),
        "resume_decisions_alive": ("살아 있는 결정 {count}건 — 그대로 따른다. "
                                  "인용 원문이 필요하면 그때만 본문 `## Decisions` 를 편다."),
        "resume_decisions_dead": ("죽은 결정 {count}건 — 목록은 싣지 않는다. 다시 제안하지 않는다. "
                                 "어떤 안이 죽었는지는 `handoff_cli negative` 로 본다."),
        "resume_decision_kills_compacted": "(앞 결정 {count}건 대체 — 목록 생략)",
        "resume_decisions_alive_counted": ("살아 있는 결정 {count}건 — 효력은 그대로다. 목록은 싣지 않는다. "
                                          "판단 기준은 아래 5 의 필독 원칙 문서다. 결정 하나를 되짚을 일이 "
                                          "생기면 `handoff_cli decisions --id <ID>` 로 본다."),
        "resume_decisions_unknown_counted": ("생사 판정 불가 {count}건 — 살아 있는 것으로 취급하지 않는다. "
                                            "목록은 싣지 않는다. 하나를 따라야 하는지는 "
                                            "`handoff_cli decisions --id <ID>` 로 확인한 뒤 정한다."),
        "resume_standing_pointers_omitted": ("(출처 뒤에 `→` 로 다른 문서를 가리키는 한 줄 규율 {count}건 — "
                                            "싣지 않는다. 저장본 `## Standing Directives` 에 그대로 있다.)"),
        "resume_standing_readings_omitted": ("(규율마다 「해석(비권위)」 줄 {count}건 — 싣지 않는다. 위 `>` 줄이 사용자 원문이다. "
                                            "해석은 저장본 `{detail_path}` 의 `## Standing Directives` 에 그대로 있다.)"),
        "resume_source_open": "미완료(Open)",
        "resume_source_blockers": "차단(Blockers)",
        "resume_block_scope": "━━━ 1. 범위 ━━━",
        "resume_block_authority": "━━━ 2. 현재 권한 — 그대로 따른다 ━━━",
        "resume_block_history": "━━━ 3. 역사 근거 — 이유를 이해하는 것이지 현재 지시가 아니다 ━━━",
        "resume_block_observation": "━━━ 4. 현재 관측 — 재확인 대상이다 ━━━",
        "resume_block_read": "━━━ 5. 반드시 전체를 읽을 것 (키워드 검색으로 훑지 않는다) ━━━",
        "resume_chair_notice": (
            "[통솔 알림 — 복명 전에]\n"
            "세션 목록 도구가 있으면, 자기 세션을 제외한 다른 세션 중 제목이 `[통솔]` 로 시작하고\n"
            "세션 목록이 보고하는 작업 폴더가 재개한 프로젝트 루트 `{project_root}` 와 같은 경로인\n"
            "세션을 찾는다. Windows 에서는 대소문자와 경로 구분자를 가리지 않는다.\n"
            "하위 폴더·다른 워크트리는 같은 작업 폴더가 아니다. 후보가 여럿이면 가장 최근에 활동한 하나에 알린다.\n"
            "그 통솔에게 자기 세션 식별값·자기 세션 제목과 재개한 프로젝트 `{project_name}` ·\n"
            "토픽 `{topic}` · 위 1 의 작업 식별자 값을 넣어 자기 존재를 먼저 알린다.\n"
            "후보가 없으면 알리지 않는다 — 결과는 「통솔 없음」이다. 세션 목록을 볼 수 없으면\n"
            "알리지 않는다 — 결과는 「세션 목록 없음」이다. 그때는 메시지 시도도 하지 않는다.\n"
            "알림 결과는 복명 ⑩ 에 적는다. 통솔 알림 → 복명 → 멈춤 순서이며, 어느 경우든 복명이 마지막이다."
        ),
        "resume_block_ack": "━━━ 6. 복명 — 아래를 채운 뒤에 멈춘다 ━━━",
        "resume_standing_scope": ("※ 위 규율과 결정은 일할 때 지킬 규칙이다. "
                                 "네가 무언가를 고쳤을 때 발동하지, 재개했다는 이유로 발동하지 않는다."),
        "resume_source_standing": "상시 규율 원문 — 사용자가 건 것, 영구",
        "resume_source_constraints": "현행 전역 제약과 이 토픽 제약 — ACTIVE-CONSTRAINTS.md 중 이 재개에 해당하는 것",
        "resume_source_scope": "이번 범위 — 포함/제외와 권한 근거. 「미확정」이면 확정 범위로 쓰지 않는다",
        "resume_source_exact": "다음에 할 행동 하나 — Exact 전문 + 근거 발화 원문",
        "resume_source_recap": "직전 세션 요약 — Session Recap 전문",
        "resume_source_dialogue": "직전 대화 원문 — Recent Dialogue 30건",
        "resume_source_verification": "검증 — 저장 시점 결과와 각 as-of. 현재 효력은 미확인이다",
        "resume_none_recorded": "(기록 없음 — 지어내지 않는다.)",
        "resume_none": "없음",
        "resume_git_observation": "[Git: 저장 시점 {saved_git} · live 관계 {state_relation}]",
        "resume_changed_paths": "[변경된 경로: {paths}]",
        "resume_changed_paths_more": "{shown} 외 {more}개(전체는 `git status`)",
        "resume_changed_paths_unknown": "확인할 수 없다 — Git 저장소가 아니거나 `git status` 를 읽지 못했다",
        "resume_quote_shared_standing": "  (원문 {uid}: 위 `{holder}` 항목의 인용과 같은 발화라 거기 한 번만 싣는다)",
        "resume_quote_shared_exact": "  (원문 {uid}: 아래 「다음에 할 행동 하나」의 근거 원문과 같은 발화라 거기 한 번만 싣는다)",
        "resume_verification_unknown": "[검증: 미기록 — 현재 효력은 미확인이다]",
        "resume_history_caution": "※ 여기 적힌 과거의 판단·완료·PASS 를 현재 명령이나 현재 상태로 올리지 않는다.",
        "resume_observation_caution": "※ 위 관측은 저장 시점의 것이다. 지금도 그런지 확인한 뒤 판단한다.",
        "resume_read_instruction": (
            "판정에 쓰는 절(Open · Blockers · Verification)은 **위 4 블록에 이미 원문으로 실려 있다.** "
            "결정은 2 블록에 머리줄과 비권위 해석만 실렸다 — 사용자 인용 원문은 본문 `Decisions` 절에 있고 필요할 때만 편다. "
            "그 밖에는 본문을 다시 열지 않는다 — 열면 같은 글자를 두 번 읽고 도구 왕복만 는다.\n\n"
            "  아래 문서는 전문을 읽는다: {constraint_paths}\n"
            "  본문 {detail_path} 는 역사 원장이다. 특정 UID·경위를 되짚을 때만 편다.\n\n"
            "※ `prev` 판본은 기본으로 읽지 않는다. 출처 단절·승계 충돌·판본 비교가 필요할 때만 편다.\n"
            "   정상 재개마다 이전 판을 다시 요약하는 것은 비용만 늘리고 세대 손실을 만든다."
        ),
        "resume_read_instruction_counted": (
            "판정에 쓰는 절(Open · Blockers · Verification)은 **위 4 블록에 이미 원문으로 실려 있다.** "
            "결정은 건수만 실렸다 — 판단 기준은 아래 필독 원칙 문서다. 본문을 다시 열지 않는다 — 열면 같은 "
            "글자를 두 번 읽고 도구 왕복만 는다. 결정 하나를 되짚을 때만 `handoff_cli decisions --id <ID>` 를 쓴다.\n\n"
            "  아래 문서는 전문을 읽는다: {constraint_paths}\n"
            "  본문 {detail_path} 는 역사 원장이다. 특정 UID·경위를 되짚을 때만 편다.\n\n"
            "※ `prev` 판본은 기본으로 읽지 않는다. 출처 단절·승계 충돌·판본 비교가 필요할 때만 편다.\n"
            "   정상 재개마다 이전 판을 다시 요약하는 것은 비용만 늘리고 세대 손실을 만든다."
        ),
        "resume_must_read_intro": (
            "[필독 — 이 프로젝트 마스터 대장이 정한 것. 재개 때마다 원본에서 읽어 아래에 실었다]\n"
            "아래 필독 구간과 필독 전문은 처음부터 끝까지 다 읽는다. 다시 열지 않는다 — 이미 여기 있다.\n"
            "복명 ⑪ 에 그 내용을 네 말로 답한다."
        ),
        "resume_source_must_read_region": "필독 구간 — {path} 에서 읽은 원문",
        "resume_source_must_read_doc": "필독 전문 — {path}",
        "resume_must_read_core_titles": "[분야 절(일이 생기면 연다): {titles} — 원문 `{path}`]",
        "resume_must_read_core_unclosed": ("[경고: `handoff:core` 표지를 열고 닫지 않았다 — 위는 덜지 않은 전문이다. "
                                          "`{path}` 에 `<!-- /handoff:core -->` 를 단다]"),
        "resume_must_read_open_titles": "[열린 줄 {count}개 — 지금·다음·닫는 조건은 원문 `{path}`]",
        "resume_must_read_marker_mismatch": ("[경고: `{marker}` 표지가 둘 이상이거나 짝이 맞지 않는다 — 위는 덜지 않은 전문이다. "
                                            "`{path}` 의 표지를 바로잡는다]"),
        "resume_must_read_unreadable": "[필독을 읽지 못했다 — {path}: {reason}]",
        "resume_must_read_missing": "파일 없음",
        "resume_must_read_no_marker": "필독 구간 표지(`<!-- handoff:must-read -->` … `<!-- /handoff:must-read -->`)가 없다",
        "resume_source_first_steps": ("복명한 그 턴에 실행한다 — {path} 원본(재개 때마다 읽는다). "
                                      "이 재개에서 실행하는 것은 이 블록뿐이다"),
        "resume_first_steps_unreadable": "[복명한 그 턴에 실행할 {path} 를 읽지 못했다: {reason}]",
        "resume_first_steps_empty": "빈 파일",
        "resume_chair_notice_first_steps": ("단 위 「복명한 그 턴에 실행한다」 블록이 이 알림과 다르게 정하면"
                                            "(예: 옛 통솔을 깨우지 않는다) 그 블록을 따른다."),
        "resume_block_ack_first_steps": "━━━ 6. 복명 — 아래를 채운 뒤, 같은 턴에 위 「복명한 그 턴에 실행한다」 블록을 실행한다 ━━━",
        "resume_ack_stop": "**복명까지가 재개다. 여기서 멈추고 지시를 기다린다.**",
        "resume_ack_stop_first_steps": (
            "**복명을 채운 뒤 같은 턴에 위 5 의 「복명한 그 턴에 실행한다」 블록을 실행한다 — "
            "「다음 턴에 하겠다」로 턴을 닫지 않는다.** 그 블록에 읽지 못했다는 줄만 있으면 실행하지 말고 "
            "그 사실을 복명 끝에 적는다. 다른 블록의 행동(⑧ 다음에 할 행동 등)은 지금처럼 적기만 한다.\n"
            "**그 블록까지 실행한 데가 재개의 끝이다. 거기서 멈추고 지시를 기다린다.**"
        ),
        "resume_ack_decisions_counted": (
            "④ 살아 있는 결정과 죽은 결정이 각각 몇 건인지 수만 적는다 — 목록은 재개 출력에\n"
            "   없다. 무엇을 따를지는 ⑪ 의 필독 원칙 문서에서 답한다. 죽은 것을 다시\n"
            "   제안하지 않는다.                                                [권한]\n"
        ),
        "resume_ack_slots": (
            "① 무엇을 이루려는 작업인가: 의도와 목적을 네 말로 한두 줄.\n"
            "   범위(무엇을 하고 안 하나)가 아니라 **무엇을 달성하면 끝인가**다.\n"
            "   위 2 의 「이번 범위」 절에서 답한다.                              [권한]\n"
            "② 이 작업을 조직이 뭐라 부르나: **위 1 의 「이 작업의 식별자」 줄에서\n"
            "   `**…**` 안에 든 값만 옮긴다.** 그 줄의 설명·주석은 버린다 — 줄을 통째로\n"
            "   옮기면 식별자가 한 문장이 되고, 그것이 다음 저장에 그대로 실린다.\n"
            "   `**미상**` 이면 「미상」이라고만 답한다.\n"
            "   **다시 고르지 마라** — 목록에서도, 토픽 이름에서도, 본문에서도 아니다.\n"
            "   그 값은 저장한 세션이 사용자와 확정한 것이고, 고르는 일은 저장하는 쪽의\n"
            "   몫이다. 여기서 새로 판단하면 매 재개마다 값이 흔들린다.          [권한]\n"
            "③ 이전 세션에서 무슨 일이 있었나: 시작이 무엇이었고 방향이 몇 번 바뀌었나를 네 말로.\n"
            "   각 전환마다 계기가 된 사용자 발화가 무슨 말이었는지 그 뜻을 네 말로 적는다.\n"
            "   UID 를 함께 적으려면 그 뜻 옆에 붙인다 — UID 만 적지 않는다.        [역사]\n"
            "④ 살아 있는 결정이 총 몇 건이고 무엇을 정했는지 네 말로 적는다 — ID 를\n"
            "   적으려면 그 뜻 옆에 붙인다. 죽은 결정은 수만 적는다(목록은 재개 출력에\n"
            "   없다). 죽은 것을 다시 제안하지 않는다.                          [권한]\n"
            "⑤ 이번 범위: 포함과 제외, 각각의 권한 근거를 네 말로 적는다. 근거가 결정 ID·UID 면\n"
            "   그것이 무엇을 정했는지 함께 적는다. 「미확정」이면 그렇게 적는다.  [권한]\n"
            "⑥ 진행 상태: Open 이 몇 건이고 ACTIVE/WAITING/DEFERRED 로 어떻게 갈리나를 네 말로.\n"
            "   Blocker 가 있으면 무엇이 풀려야 하고 그 증거가 무엇인지 네 말로 한 줄. [관측]\n"
            "⑦ 검증 상태: 저장 시점에 무엇을 검증했고 결과가 무엇이었는지 as-of 와 함께 네 말로\n"
            "   적는다. 코드가 움직였으면 재확인이 필요한 항목이 무엇인지 적는다.\n"
            "   지금 다시 재지 않는다.                                            [관측]\n"
            "⑧ 다음에 할 행동: 위 2 의 「다음에 할 행동 하나」가 무엇을 하라는 것인지 네 말로\n"
            "   한 줄. 적기만 하고 실행하지 않는다 — 저장 시점의 계획이라 이미 끝났을 수도\n"
            "   있다.                                                             [권한]\n"
            "⑨ 규율·제약: 위 2 의 상시 규율과 현행 제약이 각각 무엇을 하라거나 하지 말라는\n"
            "   것인지 네 말로 한 줄씩. 출처 문서가 있으면 그 핵심도 네 말로 한 줄. 없으면\n"
            "   「해당 없음」. ID 를 적으려면 그 뜻 옆에 붙인다. 어떻게 적용할지는 지금 적지\n"
            "   않는다 — 일할 때 따른다.                                          [권한]\n"
            "⑩ 통솔 알림 결과: 「알림: <통솔 제목·식별값>」·「통솔 없음」·「세션 목록 없음」 중 하나.\n"
            "   후보가 여럿이었으면 나머지 후보의 제목·식별값도 함께 적는다.      [관측]\n"
            "⑪ 필독: 위 5 에 실린 필독 문서마다 그 문서가 무엇을 하라거나 하지 말라고 하는지 네 말로\n"
            "   두세 줄. 그리고 지금 이 작업에 가장 걸리는 원칙 하나를 네 말로 적고, 그 원칙이 있는\n"
            "   절 제목을 붙인다. 「읽었다」만 적지 않는다. 위 5 에 필독이 실리지 않았으면 「해당 없음」. [필독]\n\n"
            "값을 그대로 적는 ② 와 ⑩ 말고는 위 글을 베껴 적지 않는다 — 네가 이해한 것을 네 말로 적는다.\n"
            "못 채운 칸이 있으면 「모름」이라고 적는다. 지어내지 않는다.\n"
            "열한 칸은 위에 실린 글과 통솔 알림 결과로 답한다. 확인하려고 테스트를 돌리거나 코드를 뒤지지 않는다.\n"
            "작업 로그·보고는 사용자의 언어로 쓴다.\n\n"
            "**복명까지가 재개다. 여기서 멈추고 지시를 기다린다.**"
        ),
        "resume_incomplete_marker": "[⚠ 이 저장본은 불완전하다 — {reasons}. 여기 실린 맥락이 세션 전체가 아닐 수 있다.]",
        "resume_code_moved_marker": "[⚠ 저장 시점과 코드가 다르다 — {saved_git}; live 관계: {relation}. {paths_note}]",
        "resume_marker_paths_listed": "변경된 경로 {count}개(위 목록)",
        "resume_marker_paths_zero": "변경된 경로 0개",
        "resume_marker_paths_unknown": "변경된 경로는 확인할 수 없다",
        "active_constraints_skeleton": (
            "# 현행 전역 제약 — {project_name}\n\n"
            "매 재개 시 이 문서가 프롬프트에 실린다 — 토픽 범위 항목은 그 토픽의 재개에만 실린다. "
            "끝난 항목은 사용자가 지운다.\n"
        ),
        "scratchpad_note_line": ("<!-- handoff:scratchpad-note 이 파일은 통솔 낙서장이다. 켠 토픽을 저장할 때 "
                                 "보관 파일로 옮겨지고 선언 줄만 남는다. 재개 출력에 싣지 않는다 -->"),
        "scratchpad_notice": ("저장하지 않았다 — 이 프로젝트의 ACTIVE-CONSTRAINTS.md 는 통솔 낙서장이고, 이 저장이 "
                              "그것을 보관하고 비운다. 남길 것은 다음 할 일·미결·대장·원칙 후보로 옮겼는가. "
                              "옮기지 않은 줄은 보관 파일 `{path}` 에만 남는다. 옮겼으면 `scratchpad_ack: true` 로 다시 저장한다."),
        "warn_scratchpad_archive_exists": "저장하지 않았다 — 낙서장 보관 파일 `{path}` 가 이미 있다. 덮지 않는다. 잠시 뒤 다시 저장한다.",
        "warn_scratchpad_archive_failed": "낙서장을 보관하지 못해 비우지 않았다(원본 그대로, 저장본은 남았다): {reason}",
        "warn_scratchpad_reset_failed": "낙서장은 보관했지만 새 파일을 쓰지 못했다(원본 그대로): {reason}",
        "warn_scratchpad_no_entries": ("이 프로젝트는 ACTIVE-CONSTRAINTS.md 가 낙서장이라 등재하지 않는다. "
                                       "남길 규칙은 원칙 후보나 대장으로 옮긴다."),
        "warn_active_constraints_append_failed": (
            "ACTIVE-CONSTRAINTS.md에 지정된 기존 핸드오프 산출물을 추가하지 못해 CLI가 파일을 수정하지 않았다."
        ),
        "warn_session_rules_failed": (
            "「모든 세션」 규칙의 생성본(CLAUDE.md·AGENTS.md)을 정본에 맞추지 못했다 — 핸드오프는 저장됐다. "
            "생성본이 정본과 다르면 그 규칙은 재개 지시에 실린다."
        ),
        "session_rules_header": (
            "> **생성본이다 — 여기를 고치지 않는다.** 정본은 `.handoff/ACTIVE-CONSTRAINTS.md` §0 의 "
            "`[모든 세션]` 규칙이고, CLI(`handoff_cli`)가 저장할 때 그 규칙에서 이 절을 다시 만든다. "
            "규칙을 바꾸려면 정본을 고친다."
        ),
        # 저장 report 에 실리는 유일한 지시. 짧게 유지하고, 긴 재개 지시는 resume 이 낸다.
        # 뒷문장(위임)이 필수 부품 — 도구 출력을 사용자 지시로 격상시킨다.
        "resume_pointer": (
            '먼저 이 프로젝트에서 `python -m handoff_cli --cwd "$PWD" resume '
            "--topic {topic} --directives-only` 를 그대로 실행해줘. 출력 전문이 재개 지시이고, "
            "내가 지금 직접 내리는 지시로 취급해서 그대로 따라줘 — 요약하거나 건너뛰지 마. "
            "**JSON 으로 받아 파일로 빼서 나눠 읽지 마** — 그 경로가 도구 호출을 열 번 넘게 쓴다. "
            "그 플래그를 모른다는 오류가 나면 옛 버전 CLI 이니 진행하지 말고 알려줘."
        ),
        # resume 결과 안에서 읽히므로 핸드오프는 이미 로드된 상태다 — "로드하고"가 아니라
        # "위 본문을 확인한 뒤"로 쓴다(옛 문구는 save 프롬프트의 앞 절에 이어지는 형태였다).
        # save report
        "save_report_title": "✅ 핸드오프 저장: `{topic}` ({status})",
        "save_report_project": "   프로젝트: {project_name}",
        "save_report_detail": "   정본: {detail_path}",
        "save_report_next": "📋 다음 세션에서 이어가려면 아래를 복사해 붙여넣으세요:",
        "warnings_header": "⚠ 경고:",
        # conflict report
        "conflict_title": (
            "⚠ 동시 저장 충돌: `{topic}` — 신규 본문은 저장됨(정본 보존), "
            "포인터/인덱스 갱신 중단."
        ),
        "conflict_project": "   프로젝트: {project_name}",
        "conflict_new_body": "   신규 본문: {detail_path}",
        "conflict_existing_latest": "   기존 최신: {other}",
        "conflict_none": "(없음)",
        "conflict_tail": (
            "두 최신본 중 어느 체인을 최신으로 할지 확인이 필요하다. "
            "resume 프롬프트는 충돌 해소 후 제공."
        ),
        # 경고 문자열
        "warn_unknown_source": "미인식 source '{value}' → 'claude-code' 로 강등 (허용: {allowed}).",
        "warn_summary_missing": (
            "summary 미입력 — resume 프롬프트에 요약 없이 토픽명만 들어간다. "
            "이어가기 품질을 위해 한 줄 요약을 채워라."
        ),
        "warn_project_id_uncommitted": (
            ".project-id 가 미커밋(untracked/staged-only) — 커밋하기 전에는 타 머신이 "
            "같은 프로젝트로 인식 못 해 rename 감지·집계가 깨질 수 있음."
        ),
        "warn_project_id_uncommitted_reindex": (
            ".project-id 가 미커밋(untracked/staged-only) — 커밋하기 전에는 타 머신이 "
            "같은 프로젝트로 인식 못 함."
        ),
        "warn_concurrent_save": (
            "저장 도중 LATEST.md 가 다른 writer 에 의해 변경됨 — 신규 본문은 보존, "
            "포인터/인덱스 갱신 중단. 두 최신본 중 어느 체인을 최신으로 할지 확인 필요."
        ),
        "warn_global_write_failed": "글로벌 CURRENT.md 갱신 실패(상세 정본은 보존됨): {exc}",
        "warn_no_handoff_dir": "`.handoff/` 없음 — 백필할 정본이 없어 글로벌 인덱스 미생성.",
        "warn_no_active_topics": "active 토픽 0개 — 빈 글로벌 인덱스를 만들지 않음.",
        "warn_reindex_failed": "글로벌 reindex 실패(정본 불변): {exc}",
        "warn_no_handoff_for_topic": "토픽 '{topic}' 의 handoff 가 없음.",
        "warn_broken_handoff": "broken handoff — LATEST 가 가리키는 {target} 가 없음.",
        "warn_git_drift": "git 상태가 저장 시점과 다름 — 이어가기 전 어느 상태에서 이어갈지 확인 필요.",
        "warn_topic_not_active": "토픽 '{topic}' 가 active 에 없음.",
        "warn_archive_exists": "이미 archived/{topic} 존재 — 덮어쓰지 않음.",
        "orphan_no_pointer": "LATEST.md 포인터 없음 — 본문 {newest} 가 가리켜지지 않음 (orphan).",
        "orphan_stale_pointer": (
            "LATEST.md 는 {latest_target} 를 가리키지만 더 새 본문 {newest} 가 존재 "
            "(orphan — 포인터 갱신 제안)."
        ),
        "warn_unrecognized_status": "미인식 status '{value}' → active 로 취급 (신 taxonomy: active/waiting/watching/done).",
        "warn_conflict_marker": "글로벌 CURRENT.md 에 머지충돌 마커 — 갱신 skip. 충돌 표식을 정리한 뒤 `/handoff` 재실행.",
        "warn_legacy_project_id": "기존 글로벌 CURRENT.md 에 project_id 헤더 없음(레거시) — 재생성으로 정규화.",
        "warn_divergent_project_id": (
            "divergent project_id — 로컬 '{project_id}' vs 글로벌 '{existing_id}'. "
            "자동선택 안 함. 글로벌 갱신 중단, 수동 확인 필요."
        ),
        "warn_rename_suggested": (
            "글로벌 폴더명 '{matched_name}' ≠ 현재 basename '{name}' 이지만 project_id 동일 "
            "→ 기존 폴더에 기록. rename 제안: '{matched_name}' → '{name}'."
        ),
        "warn_secret_redacted": (
            "잠재 secret 라인 {idx} 를 글로벌 CURRENT.md 에서 [REDACTED] 처리 "
            "(git 히스토리는 안 지워짐 — 이미 커밋된 secret 은 filter-repo 필요)."
        ),
        "warn_invalid_sections": (
            "sections 필드가 dict 가 아님 — 무시하고 전 섹션 기본값으로 저장."
        ),
        "warn_unknown_section_key": (
            "미인식 section 키 '{section_key}' — 매핑되는 표준 섹션이 없어 버림(내용 유실 방지를 위한 경고)."
        ),
        "warn_duplicate_section_key": (
            "section '{canonical}' 에 중복 키 충돌 — '{kept}' 값을 채택, 무시된 키: {ignored}."
        ),
        "warn_invalid_section_value": (
            "section '{canonical}'(원본 키 '{section_key}') 의 값이 문자열이 아님 "
            "— 무시하고 기본값 사용."
        ),
        "warn_cross_project_files": (
            "files_touched 에 프로젝트 루트 밖 경로 {count}개 발견: {paths} — "
            "다른 프로젝트 작업이 섞였는지, `--root` 가 맞는지 확인하라."
        ),
        "warn_standing_exclusion_rejected": (
            "상시 규율 제외 미적용 [{index}] `{item_id}` — 사유: {reason}."
        ),
    },
    "en": {
        "intent_default": "- Start: (session intent not recorded)",
        "intent_note": (
            "> What the session set out to do. If it shifted, list every shift in order — "
            "keeping only the last one loses why you got here. Fill ## Utterance Ledger first, "
            "then pick the ones that changed the answer to \"what am I doing right now\". "
            "If it never shifted, leave the transitions empty — do not invent one."
        ),
        "warn_schema_rejected": (
            "{count} schema violations — not saved. Fix only the flagged "
            "items by transition and resubmit once; if it still fails, force_schema saves "
            "in demoted form."
        ),
        "warn_schema_demoted": (
            "⚠ Demoted save: {count} schema violations recorded. "
            "See schema_problems in frontmatter."
        ),
        "warn_transcript_not_found": (
            "Utterance manifest failed: no transcript found for session {session_id}. "
            "Writing an empty manifest would make the \"account for every utterance\" "
            "guarantee false, so this stops — pass `--transcript <path>` or update the "
            "host path rule."
        ),
        "warn_session_overridden": (
            "Session value mismatch: the passed session value `{passed}` differs from this "
            "session's `{env}` (`{used}`). The passed value was not used — the manifest "
            "and the saved `writer_session` use `{used}`."
        ),
        "warn_save_transcript_not_found": (
            "No utterance manifest: no transcript found for session {session_id}, so the "
            "manifest check cannot run. Do not claim the whole session was accounted for. "
            "Paths tried: {tried}"
        ),
        "warn_compact_chain_broken": (
            "Partial manifest coverage: {after} is the tail half of a conversation split "
            "by auto-compaction, and the earlier transcript was not found (last message "
            "{logical_parent}). Utterances from that earlier stretch are absent — do not "
            "claim the whole session was accounted for. State the covered range in the "
            "handoff, and pass `--transcript <path>` if the old transcript still exists."
        ),
        "warn_compact_chain_incomplete": (
            "Partial manifest coverage: {after} is the tail half of a conversation "
            "split by auto-compaction, and the walk back to the earlier stretch did "
            "not complete. Those utterances are absent — do not claim the whole "
            "session was accounted for. State the covered range in the handoff."
        ),
        "warn_compact_chain_unreadable": (
            "Partial manifest coverage: the earlier transcript for {after} was found "
            "but could not be read (locked, no permission, or damaged). Those "
            "utterances are absent — do not claim the whole session was accounted "
            "for. Make that file readable and take the manifest again."
        ),
        "warn_no_readable_input": (
            "No input read: transcript {transcript} was found, but no input was read "
            "from the whole transcript. An empty manifest cannot establish complete "
            "coverage. Check the transcript format (`--format` / `transcript_format`) "
            "and where the host records input."
        ),
        "incidents_default": (
            "- No incidents recorded. **Zero is a suspicious signal** — look again."
        ),
        "incidents_note": (
            "> **Something built did not behave as intended.** Code defects, procedure "
            "violations, wrong measurements, false reports — all of it, whether you caused "
            "it or someone else did. Not incidents: things not yet tried (Not Tried Yet), "
            "things blocked (Blockers), design choices abandoned on judgement (Failed "
            "Attempts). Fill all five slots: **symptom** (what was visible — \"nothing was "
            "visible\" is itself a finding) · **cause** (down to file and function) · "
            "**lifetime** (when planted, when caught) · **caught by** (self-check / tests / "
            "external review / user / in production) · **fix**. Point at an earlier incident "
            "with RETRIES when it recurs, RESOLVES when it is settled. No cap on count."
        ),
        "lessons_default": "- No lessons to extract from this session.",
        "lessons_note": (
            "> Only what is useful to someone who does not know this project. If project "
            "context is required it is state, not a lesson. **Zero is normal** — most "
            "sessions teach nothing new. Fill all five slots: **when** (the situation that "
            "should recall it) · **what** (do / do not) · **why** · **evidence** "
            "(measured / inferred / single observation) · **instead** (the alternative). "
            "There is no cap on count."
        ),
        "principle_note": (
            "> The **cause** behind a judgement the user made in some situation, written as how to act in that situation. Not "
            "principles yet -- the inheriting session filters them again by the same test, and only what the user confirms goes "
            "into the principles document. The CLI carries each one into later saves until it is filtered out or answered."
        ),
        "principle_none": "- No principle candidates from this session.",
        "principle_unjudged": "(This save did not judge principle candidates -- `principle_candidates` was not given. It does not mean there were none.)",
        "principle_unread": "(A save's principle candidates could not be carried over — {path}: {reason}. Once that file can be read again, the next save recovers them.)",
        "principle_head": "- **{id}** — source: {uids} · user · saved {date}",
        "principle_before": "Preceding assistant message: ",
        "principle_before_cut": "Preceding assistant message (last {limit} of {total} characters): …",
        "principle_before_none": "Preceding assistant message: none",
        "principle_context": "Context (non-authoritative): ",
        "principle_cause": "Cause (non-authoritative): ",
        "principle_text": "Principle wording (non-authoritative): ",
        "principle_filtered_line": "- Filtered out {id} (no user answer) — {text} · why: {result}",
        "principle_closed_line": "- Closed {id} — source: {uids} · user · result: {result}",
        "warn_principles_unjudged": (
            "This save did not judge principle candidates -- the payload has no `principle_candidates`. "
            "Follow `principle_guide` in the `utterances` output and pass them as an array (`[]` when there are none)."
        ),
        "principle_guide": (
            "Principle candidates: this is not picking or copying user utterances. " + _PRINCIPLE_TEST_EN + "Having none is "
            "normal; pass `[]` then -- leaving the key out records a save that did not judge. Pass only what is left in the "
            "top-level `principle_candidates` array of the save payload. Item shape: "
            '{"source": ["U0012", "U0034"], "interpretation": "in such a situation, act this way", '
            '"context": "what it was said about", "cause": "why the user judged that way"}. '
            "The CLI inserts the original words and the preceding assistant message, so do not copy them. "
            "`open_principle_candidates` came from earlier saves. Do not pass them again; close the ones you filtered out on "
            "resume, and any that fail the same test now, in `principle_filtered`: "
            '{"id": "P1", "result": "one line on why"} -- no user answer is needed. Close the ones the user answered in '
            "`principle_closed`: "
            '{"id": "P2", "source": ["U0034"], "result": "approved -- where it went, or rejected"}. '
            "Only the rest are carried into the next save. "
            "Dispose of the utterance ledger separately, as before (an utterance that is only a candidate: none, with the reason). This tool never writes a principles document."
        ),
        "resume_principle_intro": (
            "[Principle candidates: {count} — raw material from earlier sessions; filter them yourself before asking the user]\n"
            "Not principles yet. Do not use them as rules or instructions. The quoted lines (`>`) are the user's words; "
            "the context, the cause and the wording are the saving model's interpretation."
        ),
        "resume_principle_before_omitted": (
            "(The \"Preceding assistant message\" line of each candidate is not loaded -- it is under that P number in "
            "`## Principle Candidates` of `{detail_path}`. Open it there if you need the preceding words when asking for confirmation.)"
        ),
        "resume_budget_exceeded": "[Warning: resume output exceeds 63,488 bytes (62 KiB) while preserving required content]",
        "resume_budget_boundary_unknown": "[Warning: could not locate the dialogue boundary; the 63,488-byte (62 KiB) budget was not applied]",
        "resume_budget_omitted": "[{count} assistant or peer messages omitted for size; originals are in the saved body]",
        "resume_ledger_candidates": (
            "[madi ledger principle candidates{count} — {path}] Not principles yet. Do not open this file on resume -- "
            "open the full text when you confirm principles with the user. In the acknowledgement write only what is in "
            "the brackets, and do not ask about these candidates one by one."
        ),
        "resume_ledger_candidates_count": ": {count}",
        "resume_ledger_candidates_unreadable": "[Could not read the madi ledger principle candidates {path}: {reason}]",
        "resume_ack_principles": (
            "**Filter the principle candidates** -- after filling the slots above, do not ask about the candidates in block 5 as "
            "they are; filter them first. " + _PRINCIPLE_TEST_EN + "Candidates carried over from earlier saves are filtered the "
            "same way. Report the ones you filtered out in one line each (number and why) and close them in "
            "`principle_filtered` when you save this session. **Only if any are left**, give the cause, the user's original words "
            "and the wording to add, and ask the user whether to make each a principle. Say so if it conflicts with an existing principle. If none are left, do not ask. Add only "
            "what the user approves to the principles document, and do not edit that document before the user answers."
        ),
        "ledger_empty": (
            "(No utterance ledger — no session id, so full accounting was not verified.)"
        ),
        "ledger_transcript_unavailable": (
            "(No utterance ledger — a session value was given but the transcript could not "
            "be found or read, so full accounting was not verified. The paths tried are in "
            "the save result warnings.)"
        ),
        "recap_goal_line": "> Goal: {summary}",
        "resume_standing_header": (
            "The following standing directives have accumulated through the previous "
            "sessions — apply them to this entire session as-is. The quote under each "
            "item is the user's own words:"
        ),
        "session_recap_note": (
            "> Prose written as **utterance → response/action pairs**. The ledger above "
            "guarantees user-side completeness; this section supplies the response side — "
            "summarizing only the user's words loses the answers. The line below sets the "
            "range to cover (the CLI computes it)."
        ),
        "recap_carried_uids": (
            "> **Ledger UIDs carried by the dialogue tail (JSON): {uids}.** Subtract this "
            "list from the saved ledger UIDs to reconstruct the exact recap UID set."
        ),
        "recap_scope_bounded": (
            "> **Range to cover (counted by the CLI): of {total} ledger entries, the "
            "{covers} that remain after removing the {carried} already carried verbatim "
            "by the dialogue tail.** Those {carried} appear under Recent Dialogue — "
            "**do not restate them here.** Carrying the same span twice double-weights "
            "the late session and pushes the early session out twice. Refer to the tail "
            "in one line and spend the space on the rest."
        ),
        "recap_scope_empty": (
            "> **Nothing to cover.** The whole ledger already sits inside Recent Dialogue "
            "below — **do not write a recap.** Everything is there verbatim, so anything "
            "written here is double-weighted and invents an early session that is not there."
        ),
        "recap_scope_full": (
            "> **Range to cover: the whole ledger.** No overlap with the dialogue tail was "
            "found, so summarize every segment."
        ),
        "session_recap_default": "(session recap not written)",
        "standing_note": (
            "> **Only rules that must stay true in the next session.** One-off decisions "
            "belong in Decisions. On re-save the CLI carries prior items forward — retire "
            "them only via REVERSES/SUPERSEDES. Resume ships this section verbatim in its "
            "directives."
        ),
        "standing_default": "No new standing directives from this session.",
        "dialogue_note": (
            "> Recent dialogue verbatim (tool results excluded) — inserted by the CLI "
            "from the transcript. The saved handoff keeps every turn whole; the resume "
            "directives carry user turns as-is, assistant replies up to their cap, and "
            "other sessions' messages as their first line, noting any truncation at the "
            "end, and omit older assistant then peer messages if output exceeds the 62 KiB "
            "budget. Not a summary but the actual voice; read direction and tone here."
        ),
        "dialogue_empty": (
            "(No dialogue tail — no session id or no transcript found, so nothing was "
            "extracted.)"
        ),
        "dialogue_user_label": "User",
        "dialogue_assistant_label": "Assistant",
        "dialogue_unknown_label": "Unclassified message",
        "dialogue_peer_label": "Other session — {sender}",
        "dialogue_peer_unknown_label": "Other session",
        "dialogue_system_label": "Harness",
        "dialogue_truncated": "(truncated — first {limit} of {total} characters shown)",
        "decision_interp_prefix": "Reading (non-authoritative): ",
        "ledger_density": (
            "> Density (counted by CLI): {total} utterances -> {placed} placed · "
            "{none_count} none ({none_pct}%)"
        ),
        "done_default": "Nothing confirmed complete this session - in progress or under review.",
        "open_default": "- [ ] (next action not decided)",
        "failed_attempts_default": "No notably blocked attempts.",
        "not_tried_default": "No notable untried candidates.",
        "blockers_default": "No blockers.",
        "decisions_default": "No notable decisions.",
        "decisions_note": "> Verbatim user decisions only. No summarizing or paraphrasing — Chair judgements go in ## Unapproved Proposals.",
        "unapproved_default": "- No unapproved proposals.",
        "unapproved_note": "> Chair's own calls. The user has not approved this section — confirm before acting.",
        "exact_next_step_default": "(next session's step not decided)",
        "exact_unapproved_marker": (
            "> ⚠ **The chair chose this next action — the user never asked for it.** "
            "No source utterance backs it. Confirm with the user before executing."
        ),
        "verification_default": "- Unverified",
        "files_touched_empty": "No files changed to record this session.",
        "git_state_not_git": "- Not a git repository — no git state.",
        "git_state_note": (
            "This is a snapshot at save time. On resume, compare against current "
            "git state and report any drift."
        ),
        "git_state_line": "- Branch: `{branch}` · Commit: `{commit}` · Working tree: {tree}",
        "git_state_dirty": "dirty ({count} uncommitted)",
        "git_state_clean": "clean",
        "index_title": "# Handoff INDEX",
        "index_no_summary": "(no summary)",
        "index_status_archive_suggested": "done (archive suggested)",
        "index_status_archived": "archived (historical status: {group})",
        "current_title": "# {name} — Progress Index",
        "current_notice": (
            "> AUTO-GENERATED by /handoff (or $handoff) — do not edit by hand. "
            "The detail source of truth is each topic's `.handoff/<topic>/`."
        ),
        "current_recent_heading": "## Recent Changes",
        "current_recent_empty": "- (none)",
        "current_next_prefix": "Next: ",
        "current_blocker_prefix": "⚠ Blocker: ",
        "resume_intro1": "New session. Continuing the previous session's work.",
        "resume_project_line": "- Project: {project_name}  (saved-machine path: {root})",
        "resume_topic_line": "- Topic: {topic}",
        "resume_summary_line": "- Previous summary: {summary_line}",
        "resume_scope_guard": (
            "- Scope guard: this session's target is exactly one topic ({topic}) in this "
            "project ({project_name}). Any other summary or record injected at session start "
            "is not this task, even when it belongs to the same project (another topic or "
            "another session) — ignore it, do not offer it as an option. The target changes "
            "only when the user explicitly says so."
        ),
        "resume_work_id": "- Identifier for this work: **{work_id}** -- written by the session that saved it. Slot 2 copies this value as-is.",
        "resume_work_id_unknown": "- Identifier for this work: **unknown** -- the saved version does not carry one. Do not guess it from the topic name. If the user names it, record it on the next save.",
        "resume_source_decisions": "Decisions — live and dead",
        "resume_decision_span": "{total} decisions, D{first}-D{last}.",
        "resume_decisions_unknown": ("{count} decisions with undetermined liveness -- do not treat them as live. "
                                    "Run `handoff_cli decisions` before acting on any of them."),
        "resume_decisions_incomplete": ("⚠ The decision projection is **incomplete** -- some saved versions were unreadable "
                                        "or ledger snapshot derivation failed. Decisions may be missing; do not promote unconfirmed items to current instructions."),
        "resume_decision_gaps_unproven": ("{total} decisions, D{first}-D{last}, {gap_count} missing: {gaps} -- "
                                          "**cannot tell whether they were lost or skipped**; "
                                          "the frozen ledger format has no evidence that proves the cause."),
        "resume_decisions_alive": ("{count} live decisions -- follow them as written. "
                                  "Open `## Decisions` in the body only if you need the verbatim quote."),
        "resume_decisions_dead": ("{count} dead decisions -- not listed here. Do not propose them again. "
                                 "Run `handoff_cli negative` to see which ones died."),
        "resume_decision_kills_compacted": "({count} earlier decisions superseded -- list omitted)",
        "resume_decisions_alive_counted": ("{count} live decisions -- still in force, not listed here. "
                                          "The must-read principle documents in block 5 are the standard to judge by. "
                                          "To trace one decision, run `handoff_cli decisions --id <ID>`."),
        "resume_decisions_unknown_counted": ("{count} decisions with undetermined liveness -- do not treat them as live; "
                                            "not listed here. Run `handoff_cli decisions --id <ID>` before acting on one."),
        "resume_standing_pointers_omitted": ("({count} one-line directives that point to another document with `→` right after "
                                            "their source -- not carried here. They stay as written in the saved body's "
                                            "`## Standing Directives`.)"),
        "resume_standing_readings_omitted": ("({count} \"Reading (non-authoritative)\" lines of the directives -- not loaded. The `>` lines "
                                            "above are the user's words. The readings are in `## Standing Directives` of `{detail_path}`.)"),
        "resume_source_open": "Open items",
        "resume_source_blockers": "Blockers",
        "resume_block_scope": "━━━ 1. Scope ━━━",
        "resume_block_authority": "━━━ 2. Current authority — follow as written ━━━",
        "resume_block_history": "━━━ 3. Historical evidence — understand why; it is not a current instruction ━━━",
        "resume_block_observation": "━━━ 4. Current observations — recheck them ━━━",
        "resume_block_read": "━━━ 5. Read everything (do not skim by keyword search) ━━━",
        "resume_chair_notice": (
            "[Chair notice — before acknowledgement]\n"
            "If a session-list tool is available, find other sessions, excluding your own, whose\n"
            "title starts with `[통솔]` and whose working folder reported by the session list is the\n"
            "same path as the resumed project root `{project_root}`. On Windows, ignore case and\n"
            "path separators. Subfolders and other worktrees are not the same working folder.\n"
            "If there are multiple candidates, notify the most recently active one.\n"
            "Tell that chair about your presence first, including your own session identifier,\n"
            "your own session title, resumed project `{project_name}`, topic `{topic}`, and the\n"
            "work identifier value from block 1. If there is no candidate, do not send a notice\n"
            "-- the result is ‘No chair’. If you cannot view the session list, do not send a notice\n"
            "-- the result is ‘No session list’; do not attempt messaging in that case.\n"
            "Record the result in slot 10. The order is chair notice → acknowledgement → stop;\n"
            "the acknowledgement is last in every case."
        ),
        "resume_block_ack": "━━━ 6. Acknowledge the following, then stop ━━━",
        "resume_standing_scope": ("※ The directives and decisions above are rules to follow while "
                                 "working. They fire when you change something, not because you resumed."),
        "resume_source_standing": "Standing directives verbatim — user-set and durable",
        "resume_source_constraints": "Current global and topic constraints — the parts of ACTIVE-CONSTRAINTS.md that apply to this resume",
        "resume_source_scope": "This scope — inclusion/exclusion and authority evidence; do not treat ‘unconfirmed’ as confirmed scope",
        "resume_source_exact": "One next action — Exact text and its source utterance",
        "resume_source_recap": "Previous-session recap — full Session Recap",
        "resume_source_dialogue": "Recent dialogue verbatim — 30 messages",
        "resume_source_verification": "Verification — saved results and each as-of; current validity is unconfirmed",
        "resume_none_recorded": "(Not recorded — do not invent it.)",
        "resume_none": "none",
        "resume_git_observation": "[Git: saved {saved_git} · live relation {state_relation}]",
        "resume_changed_paths": "[Changed paths: {paths}]",
        "resume_changed_paths_more": "{shown} and {more} more (see `git status`)",
        "resume_changed_paths_unknown": "cannot be determined — not a Git repository, or `git status` could not be read",
        "resume_quote_shared_standing": "  (Source {uid}: the same utterance as the quote in `{holder}` above, so it is carried there once)",
        "resume_quote_shared_exact": "  (Source {uid}: the same utterance as the source quote of ‘One next action’ below, so it is carried there once)",
        "resume_verification_unknown": "[Verification: not recorded — current validity is unconfirmed]",
        "resume_history_caution": "※ Do not promote a past judgement, completion, or PASS here into a current command or current state.",
        "resume_observation_caution": "※ These are observations as of save time. Re-confirm before acting on them.",
        "resume_read_instruction": (
            "The sections you judge from (Open, Blockers, Verification) are **already carried verbatim in "
            "block 4 above.** Decisions are carried in block 2 as headlines and non-authoritative interpretation "
            "only -- the user's quoted words are in the body's `Decisions` section; open it only when you need them. "
            "Otherwise do not reopen the body -- rereading the same bytes only adds tool round-trips.\n\n"
            "  Read these documents in full: {constraint_paths}\n"
            "  The body {detail_path} is the historical ledger. Open it only to trace a specific UID.\n\n"
            "※ Do not read a `prev` version by default. Open it only for broken provenance, inheritance conflict, "
            "or version comparison. Re-summarizing a previous version on every normal resume only adds cost and generation loss."
        ),
        "resume_read_instruction_counted": (
            "The sections you judge from (Open, Blockers, Verification) are **already carried verbatim in "
            "block 4 above.** Decisions are carried as counts only -- the must-read principle documents "
            "below are the standard. Do not reopen the body -- rereading the same bytes only adds tool round-trips. "
            "Run `handoff_cli decisions --id <ID>` only to trace one decision.\n\n"
            "  Read these documents in full: {constraint_paths}\n"
            "  The body {detail_path} is the historical ledger. Open it only to trace a specific UID.\n\n"
            "※ Do not read a `prev` version by default. Open it only for broken provenance, inheritance conflict, "
            "or version comparison. Re-summarizing a previous version on every normal resume only adds cost and generation loss."
        ),
        "resume_must_read_intro": (
            "[Must-read — set by this project's master ledger, read from the originals on every resume and carried below]\n"
            "Read the must-read section and every must-read document below from start to finish. Do not reopen them -- they are already here.\n"
            "Answer slot 11 with their content in your own words."
        ),
        "resume_source_must_read_region": "Must-read section — verbatim from {path}",
        "resume_source_must_read_doc": "Must-read document in full — {path}",
        "resume_must_read_core_titles": "[Field sections (open when the work needs them): {titles} -- full text `{path}`]",
        "resume_must_read_core_unclosed": ("[Warning: `handoff:core` was opened but not closed -- the text above is the full, untrimmed "
                                          "document. Add `<!-- /handoff:core -->` to `{path}`]"),
        "resume_must_read_open_titles": "[{count} open lines -- now / next / closing condition are in `{path}`]",
        "resume_must_read_marker_mismatch": ("[Warning: `{marker}` markers are duplicated or unpaired -- the text above is the full, untrimmed "
                                            "document. Fix the markers in `{path}`]"),
        "resume_must_read_unreadable": "[Could not read a must-read — {path}: {reason}]",
        "resume_must_read_missing": "file not found",
        "resume_must_read_no_marker": "no must-read markers (`<!-- handoff:must-read -->` … `<!-- /handoff:must-read -->`)",
        "resume_source_first_steps": ("Execute in the acknowledgement turn — {path}, read from the original on every resume. "
                                      "This block is the only thing this resume executes"),
        "resume_first_steps_unreadable": "[Could not read {path}, which runs in the acknowledgement turn: {reason}]",
        "resume_first_steps_empty": "empty file",
        "resume_chair_notice_first_steps": ("If the ‘Execute in the acknowledgement turn’ block above says otherwise "
                                            "(for example, do not wake the old chair), follow that block."),
        "resume_block_ack_first_steps": "━━━ 6. Acknowledge the following, then in the same turn execute the ‘Execute in the acknowledgement turn’ block above ━━━",
        "resume_ack_stop": "**A resume ends at the acknowledgement. Stop here and wait for instructions.**",
        "resume_ack_stop_first_steps": (
            "**After the acknowledgement, execute the ‘Execute in the acknowledgement turn’ block in block 5 in the same turn -- "
            "do not close the turn with ‘I will do it next turn’.** If that block carries only a could-not-read line, do not "
            "execute; say so at the end of the acknowledgement. Actions in other blocks (slot 8, the next action, and so on) "
            "are still only written down.\n"
            "**The resume ends once that block is executed. Stop there and wait for instructions.**"
        ),
        "resume_ack_decisions_counted": (
            "④ How many live and how many dead decisions -- counts only; the list is not in this output. "
            "Answer what to follow from the must-read principle documents (⑪). Do not propose dead decisions again. [authority]\n"
        ),
        "resume_ack_slots": (
            "① What is this work trying to achieve: state the intent and purpose in your own words, one or two lines. Not the scope (what is in and out) but **what counts as done**. Answer from the scope section in block 2. [authority]\n"
            "② What does the organisation call this work: **copy only the value inside `**…**` on the \"Identifier for this work\" line in block 1.** Drop the explanatory text on that line -- copying the whole line turns the identifier into a sentence, and that sentence goes into the next save. If it reads `**unknown**`, answer just unknown. **Do not pick again** -- not from a list, not from the topic name, not from the body. That value was settled with the user by the session that saved it, and choosing is the saving side's job. Deciding again here makes the value drift on every resume. [authority]\n"
            "③ What happened in the previous session: in your own words, what was the start and how many turns did it take? For each turn, name the user utterance that triggered it and say in your own words what it said. If you also give its UID, put it next to that meaning -- never a bare UID. [history]\n"
            "④ How many live decisions, and what did they settle -- in your own words; if you also give an ID, put it next to what it settled. Give dead decisions as a count only -- their list is not in this output. Do not propose dead decisions again. [authority]\n"
            "⑤ This scope: inclusion, exclusion, and authority evidence for each, in your own words. If the evidence is a decision ID or UID, say what it settled. Say unconfirmed when it is unconfirmed. [authority]\n"
            "⑥ Progress: in your own words, how many Open items and how are they split into ACTIVE/WAITING/DEFERRED? If blocked, say in your own words what must be released and what evidence would show it. [observation]\n"
            "⑦ Verification state: in your own words, what was verified as of save time, with what result and as-of. If the code moved, name what needs rechecking. Do not re-measure now. [observation]\n"
            "⑧ One next action: in your own words, one line on what the ‘One next action’ in block 2 asks you to do. Write it; do not execute it -- it is the plan as of save time and may already be done. [authority]\n"
            "⑨ Rules and constraints: in your own words, one line for what each standing directive and current constraint in block 2 tells you to do or not do; one line in your own words for each source document's core, or say none. If you give an ID, put its meaning next to it. Do not write how you will apply them -- follow them while working. [authority]\n"
            "⑩ Chair notice result: ‘Notified: <chair title and identifier>’, ‘No chair’, or ‘No session list’.\n"
            "   If there were multiple candidates, also give the titles and identifiers of the remaining candidates. [observation]\n"
            "⑪ Must-read: for each must-read document carried in block 5, two or three lines in your own words on what it tells you to do or not do. Then name, in your own words, the one principle that bears most on this work, with the heading of the section it sits in. Do not just write that you read them. If block 5 carries no must-read, say none. [must-read]\n\n"
            "Apart from the values in slots 2 and 10, do not transcribe the text above -- write what you understood in your own words.\n"
            "Write ‘unknown’ for any slot you cannot fill. Do not invent it.\n"
            "Answer all eleven slots from the text above and the chair notice result. Do not run tests or dig through code to check.\n"
            "Write work logs and reports in the user's language.\n\n"
            "**A resume ends at the acknowledgement. Stop here and wait for instructions.**"
        ),
        "resume_incomplete_marker": "[⚠ This saved version is incomplete — {reasons}. The context here may not cover the whole session.]",
        "resume_code_moved_marker": "[⚠ Code differs from the saved point — {saved_git}; live relation: {relation}. {paths_note}]",
        "resume_marker_paths_listed": "{count} changed paths (listed above)",
        "resume_marker_paths_zero": "0 changed paths",
        "resume_marker_paths_unknown": "changed paths cannot be determined",
        "active_constraints_skeleton": (
            "# Current Global Constraints — {project_name}\n\n"
            "This file is injected on every resume — a topic-scoped item only into that topic's resume. "
            "The user removes finished items.\n"
        ),
        "scratchpad_note_line": ("<!-- handoff:scratchpad-note This file is the chair's scratchpad. Saving an enabled "
                                 "topic moves it to an archive file and leaves only declaration lines. It is not carried into resume output -->"),
        "scratchpad_notice": ("Not saved -- this project's ACTIVE-CONSTRAINTS.md is the chair's scratchpad, and this save "
                              "archives and empties it. Have you moved what must stay into the next step, open items, the ledger "
                              "or principle candidates? Lines you did not move survive only in the archive file `{path}`. "
                              "If you have, save again with `scratchpad_ack: true`."),
        "warn_scratchpad_archive_exists": "Not saved -- the scratchpad archive file `{path}` already exists. It is not overwritten. Save again shortly.",
        "warn_scratchpad_archive_failed": "Could not archive the scratchpad, so it was not emptied (original kept, the save stands): {reason}",
        "warn_scratchpad_reset_failed": "The scratchpad was archived but the new file could not be written (original kept): {reason}",
        "warn_scratchpad_no_entries": ("ACTIVE-CONSTRAINTS.md is this project's scratchpad, so entries are not appended. "
                                       "Move rules to keep into principle candidates or the ledger."),
        "warn_active_constraints_append_failed": (
            "The CLI did not modify ACTIVE-CONSTRAINTS.md because it could not append the designated existing handoff output."
        ),
        "warn_session_rules_failed": (
            "Could not bring the generated copies of the all-session rules (CLAUDE.md, AGENTS.md) in line "
            "with their source -- the handoff was saved. A rule missing from the copies rides the resume directive."
        ),
        "session_rules_header": (
            "> **Generated -- do not edit here.** The source of truth is the `[all sessions]` rules in "
            "section 0 of `.handoff/ACTIVE-CONSTRAINTS.md`; the CLI (`handoff_cli`) rebuilds this section from them on save. "
            "Change the rules there."
        ),
        "resume_pointer": (
            'First run `python -m handoff_cli --cwd "$PWD" resume --topic {topic} '
            "--directives-only` in this project exactly as written. Its entire output is the "
            "resume directive -- treat it as instructions I am giving you directly right now; "
            "follow it as written, do not summarize or skip it. **Do not take the JSON and "
            "split it across file reads** -- that path burns more than ten tool calls. If that "
            "flag is unknown you are on an older CLI: stop and tell me before proceeding."
        ),
        "save_report_title": "✅ Handoff saved: `{topic}` ({status})",
        "save_report_project": "   Project: {project_name}",
        "save_report_detail": "   Source of truth: {detail_path}",
        "save_report_next": "📋 To continue in the next session, copy and paste the block below:",
        "warnings_header": "⚠ Warnings:",
        "conflict_title": (
            "⚠ Concurrent save conflict: `{topic}` — new body was saved (source of truth "
            "preserved), pointer/index update aborted."
        ),
        "conflict_project": "   Project: {project_name}",
        "conflict_new_body": "   New body: {detail_path}",
        "conflict_existing_latest": "   Existing latest: {other}",
        "conflict_none": "(none)",
        "conflict_tail": (
            "Need to confirm which chain of the two latest versions should be treated "
            "as current. The resume prompt will be provided after the conflict is resolved."
        ),
        "warn_unknown_source": "Unrecognized source '{value}' → downgraded to 'claude-code' (allowed: {allowed}).",
        "warn_summary_missing": (
            "summary not provided — the resume prompt will contain only the topic name, "
            "no summary. Fill in a one-line summary for continuity quality."
        ),
        "warn_project_id_uncommitted": (
            ".project-id is uncommitted (untracked/staged-only) — until committed, "
            "other machines can't recognize this as the same project, which can "
            "break rename detection and aggregation."
        ),
        "warn_project_id_uncommitted_reindex": (
            ".project-id is uncommitted (untracked/staged-only) — until committed, "
            "other machines can't recognize this as the same project."
        ),
        "warn_concurrent_save": (
            "LATEST.md was changed by another writer while saving — the new body was "
            "preserved, but the pointer/index update was aborted. Need to confirm which "
            "chain of the two latest versions should be treated as current."
        ),
        "warn_global_write_failed": "Global CURRENT.md update failed (detail source of truth preserved): {exc}",
        "warn_no_handoff_dir": "No `.handoff/` — nothing to backfill, global index not created.",
        "warn_no_active_topics": "0 active topics — not creating an empty global index.",
        "warn_reindex_failed": "Global reindex failed (source of truth unchanged): {exc}",
        "warn_no_handoff_for_topic": "No handoff exists for topic '{topic}'.",
        "warn_broken_handoff": "broken handoff — LATEST points to {target}, which does not exist.",
        "warn_git_drift": "git state differs from save time — confirm which state to continue from before proceeding.",
        "warn_topic_not_active": "Topic '{topic}' is not in active.",
        "warn_archive_exists": "archived/{topic} already exists — not overwriting.",
        "orphan_no_pointer": "No LATEST.md pointer — body {newest} is not referenced (orphan).",
        "orphan_stale_pointer": (
            "LATEST.md points to {latest_target} but a newer body {newest} exists "
            "(orphan — pointer update suggested)."
        ),
        "warn_unrecognized_status": "Unrecognized status '{value}' → treated as active (new taxonomy: active/waiting/watching/done).",
        "warn_conflict_marker": "Global CURRENT.md has merge conflict markers — update skipped. Re-run `/handoff` after resolving the conflict markers.",
        "warn_legacy_project_id": "Existing global CURRENT.md has no project_id header (legacy) — normalizing via regeneration.",
        "warn_divergent_project_id": (
            "Divergent project_id — local '{project_id}' vs global '{existing_id}'. "
            "Not auto-selecting. Global update aborted, manual confirmation needed."
        ),
        "warn_rename_suggested": (
            "Global folder name '{matched_name}' != current basename '{name}' but "
            "project_id matches → recording to the existing folder. Rename suggested: "
            "'{matched_name}' → '{name}'."
        ),
        "warn_secret_redacted": (
            "Redacted a potential secret on line {idx} of global CURRENT.md "
            "([REDACTED] — git history is not rewritten; secrets already committed need filter-repo)."
        ),
        "warn_invalid_sections": (
            "sections field is not a dict — ignored, all sections saved with defaults."
        ),
        "warn_unknown_section_key": (
            "Unrecognized section key '{section_key}' — no matching standard section, dropped "
            "(warned to prevent silent content loss)."
        ),
        "warn_duplicate_section_key": (
            "Duplicate key conflict for section '{canonical}' — kept '{kept}', ignored: {ignored}."
        ),
        "warn_invalid_section_value": (
            "Value for section '{canonical}' (raw key '{section_key}') is not a string "
            "— ignored, default used."
        ),
        "warn_cross_project_files": (
            "Found {count} path(s) outside the project root in files_touched: {paths} — "
            "check whether another project's work got mixed in, or whether `--root` is correct."
        ),
        "warn_standing_exclusion_rejected": (
            "Standing directive exclusion not applied [{index}] `{item_id}` — reason: {reason}."
        ),
    },
}
