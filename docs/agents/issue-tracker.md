# 이슈 추적

이슈와 작업 명세는 `CultrCamp/PDA`의 GitHub Issues에 둔다. 조회와 변경에는 `gh`를 사용한다. 쓰기 명령에는 `--repo CultrCamp/PDA`를 지정한다. 발행이나 댓글 작성 등 외부 변경 전에 작업 범위에 해당 조치가 포함되어 있는지 확인한다.

## 이슈 작업

| 작업 | 명령 |
| --- | --- |
| 생성 | `gh issue create --title "<제목>" --body-file <파일>` |
| 조회 | `gh issue view <번호> --json number,title,body,labels,comments` |
| 목록 | `gh issue list --state open --json number,title,body,labels,comments`에 필요한 `--label` 및 `--state` 필터를 적용한다. |
| 하위 이슈 연결 | 생성할 때 `gh issue create --parent <상위 번호> ...`를 사용한다. 기존 이슈는 `gh issue edit <상위 번호> --add-sub-issue <하위 번호>`로 연결한다. |
| 선행 이슈 지정 | `gh issue edit <이슈 번호> --add-blocked-by <선행 이슈 번호>` |
| 열린 선행 이슈 수 | `gh issue view <번호> --json blockedBy --jq '[.blockedBy.nodes[] \| select(.state == "OPEN")] \| length'` |
| 댓글 | `gh issue comment <번호> --body-file <파일>` |
| 라벨 변경 | `gh issue edit <번호> --add-label "<라벨>"` 또는 `--remove-label "<라벨>"` |
| 닫기 | 이슈에 처리 이유를 댓글로 남긴 뒤 `gh issue close <번호>`를 실행한다. |

하위 이슈 기능을 사용할 수 없으면 자식 이슈 본문 첫 줄에 `Part of #<번호>`를 적는다. 의존성 기능을 사용할 수 없으면 `Blocked by: #<번호>, #<번호>`를 적고 선행 이슈가 모두 닫혔는지 확인한다.

## Pull requests as a triage surface

**PRs as a request surface: no.**

## 스킬의 발행 및 조회

스킬이 발행을 요청하면 GitHub 이슈를 생성한다. 티켓을 가져오라는 요청은 이슈 조회 명령으로 처리한다. GitHub에서는 이슈와 PR이 번호를 공유하므로, 종류가 불분명하면 `gh pr view <번호>`로 확인하고 PR이 없으면 이슈를 조회한다.

## Wayfinding operations

- **맵**에는 `wayfinder:map` 라벨을 붙이고 본문에 `Notes`, `Decisions so far`, `Fog`를 둔다.
- **하위 티켓**은 맵에 하위 이슈로 연결하고 유형에 따라 `wayfinder:research`, `wayfinder:prototype`, `wayfinder:grilling`, `wayfinder:task`를 붙인다. 하위 이슈 기능을 사용할 수 없으면 맵 본문의 작업 목록에도 티켓을 링크한다.
- **다음 티켓**은 맵 순서대로 열린 하위 티켓을 살펴본다. 미배정 상태이며 열린 선행 이슈가 없는 첫 티켓을 선택한다.
- **작업 시작** 시 `gh issue edit <번호> --add-assignee @me`로 담당자를 지정한다.
- **완료** 시 결과를 댓글로 남겨 티켓을 닫고, 맵의 `## Decisions so far`에 요약과 링크를 추가한다.
