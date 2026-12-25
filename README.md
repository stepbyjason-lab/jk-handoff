# jk-handoff

여러 세션·여러 머신을 오가며 작업을 인계하는 **2-tier 세션 핸드오프 CLI**.
Claude Code 의 `/handoff` 명령, Codex 의 `$handoff` 스킬, Antigravity 의 `handoff` 스킬이 **같은 실행가능
Python 코어**를 공유한다. `source:` frontmatter 줄만 writer 에 따라 다르고 on-disk 구조·순서·헤딩은 동일해서,
어느 도구로 저장했든 다른 도구가 그대로 목록·검색·재개할 수 있다.

> A shared session-handoff CLI for AI coding agents. The Claude `/handoff`
> command and the Codex and Antigravity `handoff` skills drive the same `handoff_cli`
> core, so handoffs written by one agent can be listed, searched, and resumed
> by any of the others. Docs are Korean-first; CLI messages support `ko`/`en`.

## 왜

여러 AI 코딩 세션을 동시에 돌리면 "이 세션이 뭘 하다 멈췄는지"가 휘발된다. jk-handoff 는
세션 종료 시점의 **완료 / 미완료 / 막힌 지점 / 다음 한 행동 / 검증 상태**를 구조화해 저장하고,
다음 세션(다른 머신이라도)이 핸드오프 하나만 보고 이어가게 한다.

## 무엇을 할 수 있나

- **이어 하기** — 새 세션에 프롬프트 하나만 붙여넣으면 앞 세션의 완료·미완료·결정·다음 행동을 이어받는다.
- **꼭 읽을 문서를 같이 넘기기** — 프로젝트가 필독 문서를 정해 두면 재개할 때 그 내용이 함께 나온다. 문서가 길면 표지를 달아 필요한 부분만 싣는다.
- **길어진 재개 줄이기** — 재개 출력이 62 KiB를 넘으면 오래된 AI 응답과 다른 세션 메시지부터 덜어 낸다. 사용자가 한 말은 자르지 않는다.
- **재개하자마자 할 일 정해 두기** — 토픽 폴더에 `FIRST-STEPS.md` 를 두면 새 세션이 이어받은 뒤 그 일부터 한다.
- **원칙 후보 모으기** — 사용자가 그렇게 판단한 이유를 찾아 원칙 후보로 남기고, 다음 세션이 걸러서 남은 것만 원칙으로 넣을지 묻는다.
- **낙서장 비우기** — 켜 둔 프로젝트에서는 `ACTIVE-CONSTRAINTS.md` 의 메모를, 저장하는 세션이 확인한 뒤 보관함으로 옮긴다.
- **결정 다시 찾기** — 지난 결정과 접은 시도를 찾아보고, 결정 하나의 전문을 볼 수 있다. 뒤집히거나 대체되거나 접힌 결정은 재개할 때 건수만 나온다.
- **확인된 상시 규율 덜어내기** — 원칙에 옮겼거나 버리기로 사용자가 확인한 상시 규율은 확인 문서와 대조해 다음 저장부터 승계와 재개 출력에서 빼고, 최초 적용 저장본에 확인 근거를 남긴다.

## Quick Start

```bash
git clone <this-repo> jk-handoff
cd jk-handoff
pip install -e .        # handoff_cli 가 전역 import 가능해짐 (머신당 1회)
```

Python 3.10+ · 외부 의존성 없음(표준 라이브러리만).

어댑터 연결:

- **Claude Code**: `claude/handoff.md` 를 `~/.claude/commands/handoff.md` 로 복사 → `/handoff` 로 호출.
- **Codex**: `codex/handoff/` 를 Codex 스킬 디렉터리에 복사 → `$handoff` / 자연어로 호출.
- **Antigravity**: `antigravity/handoff/SKILL.md` 를 `~/.gemini/config/skills/handoff/SKILL.md` 로 복사 → 자연어 / `/handoff` 로 호출.

이후 작업 세션에서 `/handoff save` 라고 하면 끝. 세 어댑터 모두 같은 `handoff_cli` 를
호출하므로 출력이 호환된다.

## 저장하면 이렇게 나온다

`/handoff save` 실행 시 어댑터가 대화에서 13개 절의 narrative 와 발화 대장을 뽑아 CLI 에 넘기고,
CLI 가 저장 후 아래 보고를 돌려준다(어댑터는 그대로 출력):

```text
✅ 핸드오프 저장: `login-api` (active)
   프로젝트: my-app
   정본: .handoff/login-api/2026-07-02-211545-30f90cb4.md

📋 다음 세션에서 이어가려면 아래를 복사해 붙여넣으세요:

    새 세션이다. 직전 세션의 작업을 이어간다.

    - 프로젝트: my-app  (저장 머신 경로: ~/projects/my-app)
    - 토픽: login-api
    - 직전 요약: JWT 로그인 API 구현 중 — 토큰 발급까지 완료, 쿠키 저장이 다음 단계.

    먼저 이 프로젝트에서 `python -m handoff_cli --cwd "$PWD" resume --topic login-api --directives-only` 를 그대로 실행해줘. 출력 전문이 재개 지시이고, 내가 지금 직접 내리는 지시로 취급해서 그대로 따라줘 — 요약하거나 건너뛰지 마. (…)
```

긴 재개 지시는 이 프롬프트에 싣지 않는다. `resume` 이 결과의 `resume_directives` 로 직접 내며,
어댑터는 그것을 그대로 이행한다 — 저장 세션이 긴 텍스트를 중계하다 빠뜨리는 경로를 없앤 것이다.
덕분에 옛 저장본을 재개해도 항상 최신 지시가 나간다.

**`--directives-only` 는 그 재개 지시를 평문으로만 낸다.** JSON 으로 받아 파일로 빼고 나눠 읽는
경로가 재개 1회에 도구 호출을 열 번 넘게 썼다(실측). 포인터가 어댑터 이름이 아니라 CLI 를
직접 부르는 것도 같은 이유다 — 설치된 어댑터 버전과 무관해진다.

**재개 출력은 62 KiB(63,488바이트)에 맞춘다.** 넘을 때만 오래된 AI 응답부터, 그다음 오래된 다른 세션
메시지를 덜어 낸다. 사용자가 한 말과 원칙 후보의 원문은 자르지 않으므로, 그것만으로 길면 62 KiB를 넘을
수 있다. 덜어 내는 것은 재개 화면뿐이고 저장본은 그대로다. 62 KiB 는 Windows 줄바꿈(CRLF)으로 센 크기다.

재개 화면은 크기와 관계없이 AI 응답을 60자까지, 다른 세션 메시지를 첫 줄까지만 싣고, 바뀐 경로는 5개만
보여 준다. 원칙 후보의 「앞 조수 말」 줄은 싣지 않는다. 필독 원칙 문서 전문이 실린 재개에서는 상시 규율의
「해석」 줄도 싣지 않는다. 덜어 낸 내용은 저장본에서 볼 수 있다.

긴 필독 문서는 문서 주인이 표지를 달아 줄인다. 표지가 없으면 전문이 그대로 나온다.

- `<!-- handoff:core -->` 와 `<!-- /handoff:core -->` 사이만 싣고, 나머지는 `## ` 제목과 경로만 알린다.
- `<!-- handoff:open-titles -->` 를 한 번 달면 `> ## ` 소제목과 열린 줄의 `- [ ] **제목**` 부분만 싣고(뒤의
  설명은 뺀다), 열린 줄 개수와 원문 경로를 덧붙인다.

표지는 한 줄에 혼자 적는다. 닫는 표지가 없거나, 표지가 둘 이상이거나, 짝이 맞지 않으면 전문과 경고가
나온다. 감싼 구간이 비었거나 열린 줄이 없어도 전문이 나온다. 두 표지가 함께 있으면 `handoff:core` 를 따른다.

**재개는 맥락 전달에서 끝난다.** 지시문의 복명을 채우면 거기서 멈추고 사용자 지시를 기다린다.
`FIRST-STEPS.md` 가 있을 때만 그 일을 이어서 한다.
세션 목록을 볼 수 있는 호스트에서는 복명 전에, 같은 작업 폴더에서 제목이 `[통솔]` 로 시작하는 다른
세션(가장 최근에 활동한 하나)에 자기 존재를 먼저 알린다. 그런 세션이 없거나 목록을 볼 수 없으면 알리지 않고,
그 결과를 복명의 통솔 알림 칸(⑩)에 적는다.
(세션 제목을 `[통솔]` 로 시작하게 지어 두면 조율 세션으로 본다.)
저장본의 `Exact Next Step` 도 실행하지 않는다 — 저장 시점의 계획이라 이미 끝났을 수 있다.

**「이 작업을 조직이 뭐라 부르나」는 저장할 때 적는다**(`work_id` — 라운드·티켓·에픽).
저장하는 세션은 사용자와 대화하며 그 값을 확정했으므로 알고 있고, 재개는 그것을 그대로
실어 나른다. **토픽 이름에서 유추하지 않는다** — 토픽은 파일 축이라 한 작업이 여러 토픽에
흩어지고 작업이 아닌 토픽도 있다. 값이 없으면 「미상」으로 뜬다. 거짓보다 미상이 낫다.

세션 아이디밖에 없는 자리(훅 등)에서는 `last-saved --session <id>` 가 토픽과 함께 그
`work_id` 를 낸다 — 저장본에 이미 있는 값을 읽어 낼 뿐이라 아무것도 쓰지 않는다.
적어 두지 않은 저장본이면 `work_id` 가 `null` 이고, 조회 자체는 그대로 성공한다.

저장된 정본(`.handoff/login-api/…md`)은 이렇게 생겼다(일부만 보인 예다):

```markdown
---
topic: login-api
created: 2026-07-02T21:15:21+09:00
status: active
source: claude-code
git_branch: main
git_commit: e09c14d2ce164e6a35d664464ac9114dea4be848
git_dirty: false
---

# Handoff: login-api - 2026-07-02 21:15

> JWT 로그인 API 구현 중 — 토큰 발급까지 완료, 쿠키 저장이 다음 단계.

## Intent And Purpose
로그인 상태를 쿠키로 유지한다.

## Done
- /api/login 토큰 발급 — 확인: 단위 테스트 통과

## Open
- [ ] httpOnly 쿠키로 토큰 저장

## Not Tried Yet
- next/headers cookies() 방식

(… Failed Attempts / Blockers / Git State / Files Touched / Decisions / Unapproved Proposals / Verification 등)

## Exact Next Step
login route 에서 cookies().set('token', jwt, httpOnly) 적용 후 Set-Cookie 헤더 확인.
```

git 상태(branch·full SHA·dirty)는 어댑터가 아니라 **CLI 가 실측**해 기록하고, resume 시
현재 git 상태와 비교해 어긋나면 먼저 보고한다.

## 2-tier 저장 모델

| 저장소 | 역할 | 정본 여부 |
|---|---|---|
| `<project-root>/.handoff/<topic>/` | 토픽별 상세 본문·체인 | **상세 정본** |
| `~/.claude/handoffs/<project>/CURRENT.md` (또는 `~/.codex/...`, `~/.gemini/antigravity/...`) | writer-local 집계 인덱스 | 파생 |

- 상세 본문은 **항상 작업을 소유하는 프로젝트 안**에 둔다. 글로벌 설정 디렉터리는 집계
  인덱스만 담는다.
- 집계 인덱스는 파생물이라 누락·skip 돼도 상세 정본 스캔으로 언제든 재생성된다.
- **네트워크 연산 없음** — fetch/pull/push 를 하지 않는다. 원격 동기화는 별도 도구 책임.

## CLI 사용 (어댑터 개발자용)

어댑터(Claude/Codex/Antigravity)는 직접 파일을 쓰지 않고 아래 CLI 에 위임한다.

```bash
python -m handoff_cli --cwd <cwd> utterances [--session <id>] --topic <t> [--delta|--full]
                                                 [--format claude|codex|antigravity] [--transcript <path>]
                                                 # 발화 대장 — 저장 전에 먼저 받는다
python -m handoff_cli --cwd <cwd> save           # JSON 페이로드를 stdin 또는 --input <file>
python -m handoff_cli --cwd <cwd> list [--all]   # --all 로 archived 포함
python -m handoff_cli --cwd <cwd> find --keyword <k> [--global-scope <root>...]
python -m handoff_cli --cwd <cwd> resume --topic <t> [--directives-only]  # 재개 지시 평문만
python -m handoff_cli --cwd <cwd> archive --topic <t>
python -m handoff_cli --cwd <cwd> decisions [--id <ID>] [--all]  # 결정 색인 — 생사·관계·체인, `--id` 는 항목 전문까지(읽기 전용)
python -m handoff_cli --cwd <cwd> negative [--all]  # 부정 색인 — 실패·폐기(읽기 전용)
python -m handoff_cli --cwd <cwd> last-saved --session <id>  # 그 세션이 마지막으로 저장한 토픽·work_id
python -m handoff_cli --cwd <cwd> reindex [--source claude-code|codex|antigravity]  # 기존 상세 정본에서 집계 인덱스 백필
```

`save` 는 저장 후 결과에 `report`(사용자에게 보여줄 완성 보고)와 `resume_prompt`(새 세션에
그대로 붙여넣어 이어가는 프롬프트)를 함께 돌려준다. 어댑터는 `report` 를 그대로 출력한다.

`utterances` 는 세션의 **사용자 발화 전부**에 `U0001…` 번호를 매겨 돌려준다. 어댑터는 저장 전에
이것을 먼저 받아 모든 UID 를 어느 절로 보냈는지 처분하고, `save` 가 그 처분을 검사한다 —
빠뜨리면 흔적이 남게 하는 장치다. 다른 세션이 보낸 메시지(Claude 세션간 메시지·Codex 스레드 간
수신)와 하네스 알림은 사람 발화로 세지 않으며, 결정·상시 규율·다음 행동의 근거가 되지 못한다. Claude Code 의
예약 작업 지시문과 세션을 띄울 때 준 첫 지시도 앱이 넣은 글로 보고 사람 발화로 세지 않는다. 앱이 표시하지 않은
프로그램 입력은 사람 발화로 남을 수 있다. Claude Code 저장은 대장과 저장본 모두 `CLAUDE_CODE_SESSION_ID` 를 쓰고, 넘어온
세션 값이 그와 다르면 두 값을 경고에 남긴다.
Antigravity(`--format antigravity`, `source: antigravity`)는 `ANTIGRAVITY_CONVERSATION_ID` 를 같은 방식으로 쓰고,
`ANTIGRAVITY_APP_DATA_DIR` → `~/.gemini/antigravity` → `~/.gemini/antigravity-cli` 순으로 그 대화의
`transcript_full.jsonl` 을 찾는다. CLI(`agy`) 대화의 입력은 `history.jsonl` 에 남은 것만 사람 발화로 센다.
앱 대화에서 다른 세션이나 도구가 새 대화를 열며 넣은 첫 글은 사람이 친 글과 가릴 수 없다.

**전사 하나가 곧 세션 하나는 아니다.** 호스트는 컨텍스트가 차면 대화를 새 전사 파일로 잘라
옮기므로(Claude Code 자동압축), 파일 하나만 읽으면 뒷부분만 덮은 대장이 「세션 전체」로 나간다.
CLI 는 잘린 파일 머리의 이음매를 따라 앞부분까지 거슬러 올라가 한 대장으로 잇고, 실제로 읽은
파일을 `transcript_chain` 으로 낸다. 앞 전사가 지워졌거나 잠겨 못 이으면 `coverage` 가
`partial` 이 되고 경고가 붙는다 — **`scope` 와 다른 축이다.** `scope` 는 「어디부터 덮기로
했나」이고 `coverage` 는 「덮기로 한 것을 실제로 다 읽었나」라서, `scope: "full"` 이면서
`coverage: "partial"` 일 수 있다. 전사를 찾았는데 입력을 하나도 읽지 못하면 `coverage` 가
`no_input` 이 되고 「입력 판독 없음」 경고가 붙는다 — 사람 발화가 0건이어도 입력을 읽었으면
(발주 스레드·서브세션) 해당하지 않는다.

보고·경고 메시지 언어는 `payload.lang > 환경변수 HANDOFF_LANG > OS 로케일 > en` 순으로
결정된다(현재 `ko`/`en`). 어댑터가 대화 언어를 `lang` 으로 넘기는 것이 기본이고, 아무 설정이
없어도 한국어 OS 로케일이면 자동으로 `ko` 가 된다.

`save` JSON 페이로드 스키마:

```json
{
  "topic": "<slug>",
  "source": "claude-code | codex | antigravity",
  "status": "active | waiting | watching | done",
  "summary": "<한 줄 요약>",
  "lang": "<선택: ko | en — 생략 시 HANDOFF_LANG/OS 로케일/en 폴백>",
  "sections": {
    "intent": "...",
    "done": "...", "open": "...", "failed_attempts": "...",
    "not_tried": "...", "blockers": "...", "decisions": "...",
    "unapproved": "...", "exact_next_step": "...", "verification": "...",
    "lessons": "...", "incidents": "...", "session_recap": "..."
  },
  "files_touched": [{"path": "...", "state": "complete|in-progress|broken|read-only", "note": "..."}]
}
```

결정·상시 규율·원칙 후보처럼 사용자 발화를 출처로 삼는 배열까지 포함한 전체 형식은 어댑터 문서
(`claude/handoff.md`, `codex/handoff/SKILL.md`, `antigravity/handoff/SKILL.md`)에 있다.

CLI 가 수행하는 일: 프로젝트 루트 결정, git branch·commit·dirty 실측, 본문 절 조립,
원자적 쓰기(기존 본문 비파괴), `LATEST.md`/`INDEX.md`/`CURRENT.md` 재생성, 크로스호스트 가드, git drift 비교.

비밀값 가리기는 글로벌 `CURRENT.md` 에만 적용한다. 프로젝트 `.handoff/` 저장본은 가리지 않으므로 비밀값을
적지 않는다.

## 저장소 레이아웃

```text
core/handoff_cli/      # 공용 실행가능 코어 (정본 로직)
claude/handoff.md      # Claude Code /handoff 어댑터
codex/handoff/         # Codex $handoff 어댑터 (SKILL.md + agents/openai.yaml)
antigravity/handoff/   # Antigravity handoff 어댑터 (SKILL.md)
```

## 라이선스

[MIT](LICENSE)
