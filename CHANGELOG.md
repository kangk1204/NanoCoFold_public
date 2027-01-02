# 변경 기록

## 0.4.8rc29 · 2027-01-03

- 결과를 다시 열 때 입력과 예측 기록이 일치하는지 확인합니다. 완료되지 않은 시도에 이전 점수나 다른 구조가 표시되지 않도록 수정했습니다.
- 유효한 0점과 문자로 된 ID를 보존합니다. 실패한 기록은 순위와 완료 집계에서 제외하고, 해당 시도에 맞는 구조와 구간만 표시합니다.
- 이전 검색 목록을 갱신할 때 원본 파일을 확인합니다. 후보 선별 기준과 가중치는 유지했습니다.
- 긴 실행 로그의 마지막 문장이 빠지거나 한글이 중간에서 잘리는 문제를 수정했습니다.

## 0.4.8rc28 · 2026-12-29

- 점수를 다시 계산할 때 후보 ID와 예측 기록을 대조합니다. 이전 실행의 점수나 실패 상태가 새 결과에 섞이는 문제를 수정했습니다.
- 숫자로 시작하거나 NA로 표시된 ID를 보존하고, 중복 열이나 누락된 행을 검사합니다. 점수 정렬과 동점 계산의 정밀도를 개선했습니다. 선별 기준과 가중치는 유지했습니다.
- 결과표와 보고서에 서로 다른 시도의 파일이 섞이지 않도록 확인합니다. 저장 도중 오류가 발생하면 최초 오류와 기존 기록을 보존합니다.
- 비교 보고서는 3D 영역이 보일 때 선택한 구조를 그립니다. 그래프 지표를 바꿔도 회전과 확대 상태가 유지됩니다.

## 0.4.8rc27 · 2026-12-28

- 저장된 결과를 열 때 평가 완료 여부와 후보별 점수, 순위를 대조합니다. 서로 맞지 않는 기록이 선별 결과에 표시되는 문제를 수정했습니다.
- 저장이 끝나지 않았거나 내보내는 도중 파일이 바뀌면 내보내기를 중단합니다. 저장 실패 시 기존 파일을 보존하고 처음 발생한 오류를 표시합니다.
- 중복된 행 번호로 다른 후보의 점수가 섞이거나 CSV를 읽을 때 작은 점수 차이가 사라지는 문제를 수정했습니다.
- 비교 보고서에서 실행 조건과 점수 기록의 중복·누락을 확인합니다. 기존 선별 기준과 가중치는 유지했습니다.

## 0.4.8rc26 · 2026-12-27

- 저장한 결과를 열 때 후보 ID와 서열, 예측 엔진, 구조 파일이 서로 맞는지 확인합니다. 다른 후보의 점수나 순위가 표시되는 문제를 수정했습니다.
- 모델 기록이 누락되거나 중복되면 완료 상태와 남은 시간을 잘못 표시하지 않도록 수정했습니다.
- 유효한 0점과 결측값을 구분하고 비정상 수치가 순위에 섞이는 문제를 수정했습니다. 기존 선별 기준과 가중치는 그대로 유지했습니다.
- 결과 ZIP 저장에 실패해도 기존 파일을 보존하고, Excel에서 긴 내용을 확인할 수 있도록 내보내기를 개선했습니다.

## 0.4.8rc25 · 2026-12-26

- 재채점할 때 NA, NULL, 앞에 0이 붙은 후보 ID와 모델 번호를 그대로 유지합니다. 새 실행부터 후보 표의 변경 여부를 확인합니다.
- 후보 ID가 중복되거나 같은 번호의 구조 파일이 여러 개면 잘못된 결과를 선택하지 않도록 오류를 표시합니다.
- 외부 점수표의 후보, 위치, 원본 일치 여부를 확인합니다. 새 점수가 제대로 저장되기 전까지 기존 파일을 유지합니다.
- 저장에 실패한 단계가 나중에 완료로 기록되는 문제를 수정했습니다.
- 공용 MSA 서버에서 다음 조회 시각을 지정하면 다시 시작해도 그 시각까지 기다립니다.

## 0.4.8rc24 · 2026-12-25

- 공동 서버에서 로그인 계정과 요청 번호로 환경 확인을 추적합니다. 대기열 갱신이 멈춰도 간단한 환경 확인의 시작 대기 한도를 별도로 확인합니다.
- 진단 요약에 마지막 대기열 처리 시각을 표시하고, 시작 전 대기와 점검 중 시간 초과를 구분합니다.
- 늦은 응답으로 배치가 미제출로 돌아가는 문제와 과거 결과 목록 때문에 첫 화면이 멈추는 문제를 수정했습니다.
- 공용 MSA의 요청 제한과 접수 불확실성을 구분하고 인증서·연결 오류를 최종 메시지에 남깁니다.
- 별도 비교 보고서에서 범위를 벗어난 양방향 ipTM과 음수 PAE를 내보내기 전에 차단합니다.

## 0.4.8rc23 · 2026-12-19

- 같은 GPU에서 실행한 결과를 재사용할 때 접수와 실행의 장치 설정을 일치시킵니다. 장치를 확인할 수 없거나 실행 환경이 바뀌면 새로 계산합니다.
- 웹 실행 로그가 길어져도 이번 실행의 첫 통신 오류와 총건수를 맨 위에 표시합니다.

## 0.4.8rc22 · 2026-12-18

- 개인용은 터미널에 표시된 전체 주소로 접속합니다. 공용 MSA 동의는 브라우저별로 확인합니다.
- 연습 결과에 표시를 추가하고 발주 파일 생성을 차단했습니다. 측정 가능한 가중 지표가 없으면 순위를 보류합니다.
- 환경 확인의 GPU 대기와 실행을 각각 10분으로 제한합니다. 사내망 연결 오류와 재시도 상태를 구분합니다.
- 입력 검토와 실행 설정의 일치 여부, 보고서·차트·키보드 이동, 화면과 설치본의 빌드 확인을 개선했습니다.

README 기본판은 영어입니다. 웹은 첫 방문 시 브라우저의 한국어·영어 설정을 따르며, 저장된 선택과 URL의 언어 지정이 우선합니다. README 상단에서 한국어판으로 이동할 수 있고, 플랫폼 및 새 오프라인 보고서는 English/한국어를 즉시 전환하고 선택을 저장합니다. 입력·후보 ID·서열·수치·원본 로그·설정은 번역하거나 변경하지 않습니다. 언어 전환 시 사본 수 입력·체인 체크박스·선택한 모델과 PAE를 유지합니다. (2026-10-15)


## 0.4.8rc21 — 2026-12-17

GPU 잠금 폴더를 만들 수 없거나 예약량이 장치 한도를 넘으면 해당 작업에 설정 오류를 표시합니다. 환경 확인은 실행 직전에도 10분 제한을 확인하며, 시간이 지난 뒤에도 대기 사유를 볼 수 있습니다.

An invalid GPU lock directory or an impossible memory reservation now reports a configuration error on that job. Environment checks enforce the deadline after acquiring the database write lock and keep the wait reason visible after timeout.

## 0.4.8rc20 — 2026-12-17

같은 환경 확인을 여러 탭에서 눌러도 점검은 한 번만 진행합니다. 서버를 다시 켜도 대기 한도를 지키며, 취소 중인 분석에 새 요청이 연결되는 문제를 고쳤습니다. 취소·중단과 GPU 설정 오류 안내도 구분했습니다. 절단형 대조 구조 파일을 중복 처리하던 결과 재사용 오류도 수정했습니다.

Identical pending checks are shared across tabs for the same account. Waiting checks respect their deadline across restarts. New submissions skip cancelling jobs. The UI distinguishes cancellation, interruption and GPU settings errors. The result catalog now fingerprints the cleaved control input once.

## 0.4.8rc19 — 2026-12-17

환경 확인은 다른 작업의 예약을 제외하고 GPU 여유가 있으면 바로 시작합니다. 대기 사유를 표시하고, 10분 동안 자리가 나지 않으면 대기 중인 점검만 종료합니다. 환경·설치에서 다시 시작할 수 있습니다. 분석과 기존 결과는 유지됩니다.

Environment checks can share available GPU capacity with analyses. The UI explains the wait. If capacity remains unavailable for 10 minutes, only the waiting check expires. Retry from the environment page. Analyses and saved results are preserved.

## 0.4.8rc18 — 2026-12-13

예전 구조 파일에서 가져온 Seed가 실행 설정에만 있으면 비교 화면과 Excel에 ‘설정값’으로 표시합니다. JSON에서는 모델 Seed와 설정값을 구분합니다.

Saved comparisons now distinguish configured seeds from recorded model seeds in the viewer, Excel and JSON.

## 0.4.8rc17 — 2026-12-13

저장된 예측을 같은 서열의 다른 모델이나 참조 구조와 비교할 수 있습니다. 구조 비교에서 3D를 겹쳐 보고 한영 Excel, JSON, PNG를 저장하세요. 기존 선별과 점수는 유지됩니다.

Compare saved predictions with other models of the same sequence or with reference structures. Overlay models and export comparison tables, JSON and PNG in the browser. Existing scores and selections are unchanged.

## 0.4.8rc16 — 2026-12-12

RF2 confidence values use declared units or the native score format. Extracted RF2 targets are checked against the actual input coordinates, including cropped targets. BoltzGen recovers full partner chains from the original structure, and ColabFold reads single-query A3M files for identical chains. Mock runs now record that the native RFantibody tools were skipped.

RF2 신뢰도 점수의 단위를 바로잡고, 잘라낸 표적도 입력 서열과 출력 구조가 일치하는지 확인합니다. BoltzGen은 잘린 파트너 체인을 원본 구조에서 복원하고, ColabFold는 동일한 두 체인의 MSA를 읽습니다. 연습 실행에서는 외부 RFantibody 도구를 실행하지 않았다고 기록합니다.

- 환경 확인 상세에서 필수 점검을 통과해야 ‘분석 준비하기’가 표시됩니다. 미충족 항목은 상세에서 바로 확인할 수 있습니다.
- Job details now offer analysis preparation only after required checks pass and show which checks need attention.
- `nanocofold design`으로 실행해도 완료 후 작업 폴더에 `report_delivery.zip`이 저장됩니다.
- `nanocofold design` now saves `report_delivery.zip` in the run directory on completion.

## 0.4.8rc15 — 2026-12-09

작업을 제출하면 새 접수, 기존 작업 연결, 저장 결과 연결을 구분합니다. 환경 확인에는 GPU 대기 시간과 실제 점검 시간이 따로 표시됩니다. ZIP 설치는 새 ZIP의 `update.sh --installed-at`으로 업데이트할 수 있습니다.

Submission receipts distinguish new jobs, existing jobs and saved results. Environment checks show GPU wait and check time separately. The ZIP updater now accepts the original installation folder.

## 0.4.8rc14 candidate — 2026-12-01

Variant evaluation checks the input framework before screening CDR-derived sequences. Researcher exploration offers single-predictor runs and independently selected Chai-1, Boltz-2, OpenDDE and ColabFold comparisons. Existing releases, analysis results and scoring criteria are unchanged.

기존 나노바디 변이 평가에서 CDR 치환 후보를 예측하기 전에 입력 백본 서열이 그대로인지 검증합니다. 연구자 탐색에서 단일 엔진을 실행하거나 Chai-1·Boltz-2·OpenDDE·ColabFold 조합을 골라 같은 후보를 독립 평가할 수 있습니다. 기존 릴리스, 분석 결과, 점수 기준은 유지합니다.

## 0.4.8rc13 source update — 2026-11-18

First visits follow the browser’s Korean or English preference. Input guidance matches each analysis mode, and environment checks give the installer command. Unrequested hotspot checks display “Not applicable”; original thresholds and decisions remain available. Initialization reports the files it creates, and report warnings are translated.

첫 방문은 브라우저 언어를 따릅니다. 분석 목적별 입력 안내와 환경 설치 명령을 표시하고, 요청하지 않은 결합 부위 기준은 ‘해당 없음’으로 구분합니다. 초기화의 생성 파일 보고와 한영 경고도 바로잡았습니다. 원본 기준과 판정은 유지합니다.

## 0.4.8rc13 source update — 2026-11-17

Report details now label controls consistently and keep missing metric values translated after language changes. Repeated explanations are shorter in both languages.

보고서 상세의 대조군 표시와 미평가 값의 언어 전환을 바로잡았습니다. 한영 반복 안내를 간결하게 줄였습니다.

WT and parent controls now have a separate caption and filter. Decision guides cover all six statuses in Korean and English, including static reports. Warnings use the same criteria terminology. Stored scores, flags and selection rules are unchanged.

WT·원본 대조군을 별도 표시·필터로 구분합니다. 정적 보고서를 포함한 한영 판정 안내에 여섯 상태를 설명하고, 경고의 용어를 맞췄습니다. 저장된 점수·판정값·선별 기준은 유지합니다.

Reports and result tables use “Criteria not met” for candidates below the automatic selection criteria. A collapsed decision guide explains this separately from review holds, incomplete assessments and calculation errors. Scores and selection rules are unchanged.

보고서와 결과 표의 ‘부적격’을 ‘기준 미충족’으로 바꿨습니다. 접힌 ‘판정 안내’에서 검토 보류·미평가·계산 오류와의 차이를 확인할 수 있습니다. 점수와 선별 기준은 그대로입니다.

The local and downloaded reports now show the same RF2 evaluation-limit reason as the hosted site, in Korean and English. Site release checks require an explicitly selected public package and run all cross-package checks. The private Linux process test is skipped on macOS. Existing results and selection criteria are unchanged.

로컬·다운로드 보고서의 RF2 평가 수 제한 사유를 운영 사이트와 동일하게 표시합니다. 한영 표현을 함께 검증하며, 사이트 릴리스 검사는 지정한 공개 패키지와의 교차 검사를 모두 실행합니다. 비공개 Linux 프로세스 검사는 macOS에서 제외합니다. 기존 결과와 선별 기준은 변경하지 않습니다.

ColabFold records its prediction manifests, and engine comparisons withdraw only manifests deliberately moved into query receipts. Re-scoring preserves prediction sources and values. Empty stage records stop re-scoring instead of falling back to design coordinates. A rejected re-score preserves an unchanged completed publication. All shipped Node contracts now run with pytest. Researcher input responses use portable paths; local owners and administrators retain installation paths.

ColabFold 예측 목록과 엔진 비교의 파일 이동 기록을 바로잡아 재점수화 시 출처와 값을 유지합니다. 단계 기록이 비어 있으면 다른 단계로 대체하지 않고 복구 방법을 안내합니다. 결과를 바꾸기 전에 거부된 재점수화는 기존 완료 상태를 유지합니다. 모든 Node 계약 검사를 pytest에 연결했고, 일반 연구원에게는 서버 경로를 상대경로로 표시합니다. 개인 설치 소유자와 관리자는 설치 경로를 확인할 수 있습니다.

The next-step button shows “Saving MSA preference…” until the preference is saved. Slow responses no longer leave an immediate click on the previous step.

MSA 동의 저장 중에는 다음 버튼에 저장 상태를 표시합니다. 응답이 느릴 때 바로 다음을 눌러 이전 단계에 남는 문제를 고쳤습니다.

Maturation re-scoring now retains the candidate's generation method (`dms` or `random`) separately from the prediction engine. Scores, rankings and selection criteria are unchanged.

성숙화 재채점 시 후보 생성 방식(`dms` 또는 `random`)과 예측 엔진 출처를 각각 유지합니다. 점수·순위·선별 기준은 바뀌지 않습니다.

## 0.4.8rc13 — 2026-11-16

MSA approval keeps the selected checkbox state while saving. Revocation blocks previously reviewed submissions and resumes, and imported refusals remain explicit. Score-only runs use recorded prediction stages and hashes rather than old folders selected by a new option. API responses use workspace-relative paths. The bilingual collaborator guide distinguishes result-data ZIPs from the separate offline HTML. Browser release checks and offline-template regeneration are part of the release procedure.

Random mutation settings now show a generation Seed. The run screen explains result reuse and keeps the recompute choice visible. Completed model counts are distinct from eligible candidate counts. All prediction engines evaluate the same candidate sequences; their structures, scores and selected candidate lists can differ.

For legacy runs without prediction-stage receipts, score-only publication uses the primary stage, not an unrecorded old Boltz-2 re-score directory. Explicit re-scoring can therefore select a different source than an older release. Existing files are not automatically recomputed. See [re-scoring and recovery](docs/rescoring.en.md).

MSA 동의 저장 중 체크 상태를 유지합니다. 동의 해제 후에는 기존 검토본도 제출·재개할 수 없으며, 가져온 설정의 명시적 거부는 보존합니다. 점수 재계산은 실제 예측 단계와 해시 기록을 사용해 이전 단계의 결과가 섞이지 않도록 했습니다. API 응답은 작업 공간의 상대 경로를 사용합니다. 한영 안내문의 결과 ZIP·오프라인 HTML 경로를 정정하고 브라우저 검사와 템플릿 일치 검사를 릴리스 절차에 포함했습니다. 기존 결과와 선별 기준은 변경하지 않습니다.

무작위 변이 설정에 변이 생성 Seed를 표시합니다. 실행 화면에서 결과 재사용과 새 계산을 선택할 수 있으며, 모델 계산 완료 수와 적격 후보 수를 구분해 안내합니다. 각 예측 엔진은 같은 후보 서열을 평가하며, 구조·점수·선별 목록은 달라질 수 있습니다.

단, 예측 단계 기록이 없는 구형 실행을 직접 재점수화할 때는 기록되지 않은 과거 Boltz-2 재평가 폴더 대신 기본 예측 단계를 사용합니다. 예전 버전과 게시 출처가 달라질 수 있으며, 기존 파일을 자동으로 다시 계산하지는 않습니다. [재점수화·복구 안내](docs/rescoring.ko.md)를 확인하세요.

## v0.4.8-install.13 — 2026-11-14

Results opened from the database now remain selected even when older than the 25 most recent runs. Opening a different analysis clears the previous candidate filters. The input review shows the comparison workflow’s selected MSA source. Exported reports retain the chosen language on another computer.

DB에서 연 과거 분석도 실행 선택에 표시합니다. 다른 분석을 열면 이전 후보 검색 조건을 초기화합니다. 실행 전 요약에는 실제 비교 설정의 MSA 출처를 표시하며, 내보낸 보고서는 다른 컴퓨터에서도 선택한 언어로 열립니다.

## v0.4.8-install.11 — 2026-11-13

The language menu now becomes available when it can accept the first choice, including in large offline reports. The beginner video follows a real CDR3 run from input to sequence, structure, Excel and an offline report. The compute package remains 0.4.8rc12. Existing reports are unchanged; export a new copy for the updated controls.

## v0.4.8-install.9 — 2026-11-13

The collaborator guides now lead to the current installer. The English and Korean READMEs give separate starting points for a new installation, an update, and access to a shared lab server.

한영 공동연구자 안내에서 현재 설치본을 받을 수 있습니다. README 첫 화면에서 새 설치, 기존 설치본 업데이트, 연구실 서버 접속 중 필요한 경로를 고를 수 있습니다.

## v0.4.8-install.8 — 2026-11-13

Lab administrators and researchers can change their own password after signing in. The change signs that account out on every device. Running analyses and saved results are unaffected.

연구실 관리자와 연구원은 로그인 후 본인 비밀번호를 변경할 수 있습니다. 변경하면 해당 계정으로 접속한 기기에서 다시 로그인해야 합니다. 실행 중인 분석과 저장된 결과는 유지됩니다.

## v0.4.8-install.7 — 2026-11-13

Several researchers can sign in at the same time. Single-engine analysis uses the installation configured by the lab administrator. The submission screen waits while the server verifies large model files.

연구원 여러 명이 동시에 로그인할 수 있습니다. 단일 엔진 분석에서는 관리자가 설치한 엔진을 그대로 사용합니다. 모델 파일 검증이 오래 걸려도 제출 화면에서 접수를 기다릴 수 있습니다.

## v0.4.8-install.6 — 2026-11-13

A searchable candidate table links each VHH sequence to its saved structure, metrics and report. Excel exports include all filtered rows. GPU jobs can run together when measured utilization and reserved memory allow. Researchers see their own submissions by default. One locally activated administrator can review all results and change lab-wide visibility.

후보 표에서 검색·정렬한 서열의 구조와 보고서를 열고 검색 결과 전체를 Excel로 저장할 수 있습니다. GPU의 실제 사용률과 작업별 메모리 예약을 확인해 여유가 있으면 동시 실행합니다. 연구원은 기본적으로 본인 제출분을 보고, 관리자는 전체 결과 조회와 연구실 열람 권한 설정을 담당합니다.

## v0.4.8-install.5 — 2026-11-13

Search saved runs by candidate ID or VHH sequence, then open the corresponding structure. Completed runs display eligible candidates ranked first in each engine’s saved final selection.

후보 ID와 VHH 서열로 과거 분석을 검색하고 예측 구조를 열 수 있습니다. 완료된 분석에는 엔진별 최종 선별표의 적격 1위를 표시합니다.

## v0.4.8-install.4 — 2026-11-13

The installed app shows when MSA needs external consent, how to connect from another desk, and how to start the next analysis. A shortcut lists candidates that passed the recorded eligibility criteria.

실행 조건에서 MSA 전송 동의 여부를 확인하고, 환경·설치에서 다른 자리의 접속 방법을 볼 수 있습니다. 작업 화면에서 다음 분석으로 이동하고, 후보 표에서는 기록 적격 후보를 한 번에 볼 수 있습니다.

## v0.4.8-install.3 — 2026-11-13

Select a candidate to see its VHH sequence above the structure, copy the amino acids, or save that candidate as FASTA. The same controls are available in newly exported reports.

후보를 선택하면 구조 그림 위에 VHH 서열이 표시됩니다. 서열을 복사하거나 선택한 후보 하나를 FASTA로 저장할 수 있습니다. 새로 내보내는 보고서에서도 사용할 수 있습니다.

## v0.4.8-install.2 — 2026-11-13

A shared installation can track submissions by researcher and search a common results table. GPU jobs wait for free memory and compute capacity. After a submission, the input wizard starts the next analysis at step one. [Shared lab setup](docs/shared-lab.en.md)

여러 자리에서 한 서버에 접속해 각자의 계정으로 분석을 제출하고 공용 결과 표에서 담당자로 검색할 수 있습니다. GPU가 사용 중이면 작업은 대기합니다. 작업 접수 후 입력 화면을 다시 열면 첫 단계에서 새 작업을 준비할 수 있습니다. [연구실 설정 안내](docs/shared-lab.ko.md)

## v0.4.8 — 2026-11-12

This GitHub release includes a short introduction and a full walkthrough recorded on the public build at `93b94de`. The walkthrough covers installation on Ubuntu, the four analysis modes, result interpretation, and searching the results database. The CLI and reports identify the compute build as `0.4.8rc12`.

이번 GitHub 릴리스에는 공개 커밋 `93b94de`에서 촬영한 소개 영상과 전체 실습 영상을 담았습니다. Ubuntu 설치부터 네 가지 분석 모드의 실행, 결과 해석, 결과 데이터베이스 검색까지 따라 할 수 있습니다. CLI와 보고서에 표시되는 계산 버전은 `0.4.8rc12`입니다.

## 0.4.8rc12 — 2026-11-02

Environment checks show readable names, required or optional status, and the next action. Original diagnostic records remain available in closed details. Terminal job notices follow the selected language, and invalid complex FASTA has one inline error.

환경 확인에 쉬운 항목명·필수/선택 상태·다음 조치를 표시하고, 진단 원문은 접힌 상세 기록에 보존합니다. 작업 종료 안내의 한영 전환과 복합체 FASTA 오류 중복 표시를 수정했습니다.

## 0.4.8rc11 — 2026-11-02

구조 입력의 수동 핫스팟 지정과 서열 입력의 자동 추천을 구분해 안내합니다. rc10의 설정 표시·업데이트 개선을 포함합니다.

## 0.4.8rc10 — 2026-11-02

현재 적용되는 백본·평가·선별 수를 표시하고, 작은 시작 설정을 유지한 채 분석 규모를 조절할 수 있도록 입력을 정리했습니다. 여러 엔진 비교에서는 적용되지 않는 단일 엔진 선택기를 숨깁니다. 핫스팟 추천 제외와 실제 분석 구간을 구분하고, 실행 버전을 화면 하단에 표시합니다. 계산 기본값·선별 기준·기존 결과는 유지합니다.

업데이트는 검증된 설치본의 Python을 사용합니다. 시스템 Python과 SQLite 버전 차이로 기존 작업 DB를 열지 못하던 경로를 보완했습니다.

공개 배포본에는 Git·ZIP 설치별 업데이트 안내를 추가했습니다. 기존 설치 위치에서 `bash update.sh`로 갱신한 뒤 웹을 다시 열면 됩니다. GPU 계산이나 모델 가중치 재설치는 필요하지 않습니다.

## 0.4.8rc9 — 2026-10-17

Specificity campaigns apply the declared maturation library strategy, variant bounds and design engine selection. Managed core installation recovery and CLI/update exclusion protect existing work. The Site's selected-model PAE export includes verified numerical values, and legacy report scope captions follow the selected candidate. Final tests and deployment acceptance are recorded separately; historical results are preserved.

특이성 캠페인의 변이 생성 전략·상한·설계 엔진 선택, 관리 core 설치 복구와 CLI 실행 중 업데이트 차단을 보완했습니다. Site의 선택 모델 PAE 다운로드는 검증된 전체 수치를 포함하며, 기존 보고서의 범위 라벨은 선택 후보를 따릅니다. 최종 검사·운영 배포 확인은 별도 영수증으로 구분하고 기존 결과는 보존합니다.

Mobile account/sign-out remains accessible; disconnected status and the 320px step rail fit small screens. Comparison errors, engine labels/colors and empty-state guidance follow the selected language. Chart summaries and raw-data alternatives improve access. Original identifiers, sequences, scores and selection gates are preserved.

Fresh explicit CLI run directories record their computation version under the run lock. Existing results are never relabelled with a newer computation version. The whole-target residue property table is labelled accurately, folded by default and linked to the full CSV. Receipts distinguish recorded PAE metric precision from composite-score precision.

Source-update instructions identify which module runs. Retention still rejects symbolic links and explains how to choose the real path. Local Site database setup uses explicit local migrations. Private CI timeout is 90 minutes; public full tests enable Chromium and retain installed-wheel HTML checks. Exact final qualification results belong to the separate final-commit receipt; see [validation scope](docs/VALIDATION.md).

모바일 계정·로그아웃, 미연결 배지·단계 표시, 한영 오류·엔진 표시·빈 상태를 보완했습니다. 새 CLI 계산 버전 출처, 전체 표적 잔기 표의 의미, 저장된 지표와 종합점수의 정밀도 설명을 구분합니다. 기존 결과·삭제 방어·과학 기준은 유지합니다. 개발용 소스 실행·로컬 DB 초기화·CI 검증 범위를 안내합니다.

## 0.4.8rc2 — 2026-10-14

Boltz molecules 자료의 반복 무결성 검사를 제한된 프로세스 내 캐시로 재사용합니다. 최초 전내용 검사는 유지하고 파일 정보·링크·목록이 바뀌면 다시 검증합니다. 첫 복합체의 세 프로필 설치와 모든 기능의 `all` 설치 안내를 일치시켰습니다. 최초 전체 설치와 이후 수정 wheel의 준비 상태, 전체 소프트웨어 검사는 [검증 기록](docs/VALIDATION.md)에 별도로 기록합니다.

모델별 구조·PAE·신뢰도 자료와 체인 SASA를 재사용하고, 무접촉 또는 가중 계면 지표 미평가 행은 상대 순위·선별을 보류합니다. 일반 복합체의 관심 체인쌍과 평가된 쌍의 min/max 범위를 기록하고, 여러 사본의 참조 대응·동일 서열 대칭 비교를 명시했습니다. MSA 계보의 치환 한도는 계산 전에 검사하며, 검증된 별도 캐시를 원자적으로 발행하고 실제 MSA 내용을 재사용 정체성에 포함합니다.

공개·비공개의 실행 코어와 결과 스키마를 통일했습니다. 저장 run의 일반 보고서에도 전체 모델·PAE의 MolStar 탐색을 포함하고, 복합체 제어는 일반 체인 명칭을 사용합니다. 창 크기를 바꿔도 수동 회전·확대를 유지하며 명시적인 전체 구조 맞춤은 그대로 제공합니다. 실제 소프트웨어·GPU·PyMOL 검증 범위와 한계는 [검증 기록](docs/VALIDATION.md)에서 구분합니다.

기록된 ipTM 범위를 표·정렬·상세·차트에서 같은 명칭으로 표시하고, 범위가 기록되지 않은 과거 결과는 확인 불가로 구분합니다. 성공 모델의 빈 오류 값은 미평가와 구분합니다.

원본 엔진 좌표와 표시 좌표의 출처 계약을 통일하고, 보존된 원본의 해시를 확인한 뒤 원본 다운로드를 제공합니다. rc1 native 계산 증거와 rc2 표시·배포 검증을 별도로 기록하며, 기존 계산 원본과 이전 전달 ZIP은 보존합니다.

PyMOL 인계 스크립트가 서버 절대경로 대신 자신의 위치에 상대적인 좌표 경로를 사용하도록 보완했습니다. 전체 폴더를 옮긴 뒤 File → Open으로 읽는 경로를 안내하며, 이전 스크립트·좌표·실패 기록은 보존합니다. GPU 재실행과 실제 PyMOL 검증의 최신 완료 범위는 검증 기록과 새 전달 묶음의 상태 파일에서 구분합니다.

PyMOL의 계면 선택을 같은 객체의 기준 체인으로 제한해 다른 모델의 체인이 선택에 들어오는 표시 결함을 수정했습니다. 최초 uv 준비의 대기 기한·중단 복구와 HMMER 다운로드의 기한·재시도를 보완했습니다. 첫 복합체는 실제 확인한 `complex → colabfold → opendde` 설치 순서로 안내하며, 모든 기능의 `all` 설치는 선택 경로로 구분합니다.

## 0.4.8rc1 — 2026-10-13

공동연구자 검토용 배포 후보입니다. README의 한 가지 설치·시작 경로와 실제 네 단계 화면을 맞추고, 목적별 공개 예제·시작 로딩/재시도·대안 입력의 전환과 복원을 정리했습니다. 일반 complex의 네 엔진 비교, 체인·사본·native confidence/PAE 대응과 선택 샘플의 출처를 기록합니다.

미평가 적격·CDR 위험·순위 처리, CDR3 군집의 순서 의존, 다중 체인 pair confidence, 부위/좌표 지원 범위, 채점·보고서·ZIP 전달 상태와 경로 익명화를 수정했습니다. 소프트웨어 확인·새 GPU 결과·과거 v0.4.1 output을 구분하는 전달 묶음과 분석 과정 안내를 제공합니다.

비공개 앱·wheel의 공개 예제 자원과 실제 HTML 시작을 확인하고, 핵심/상세 결과 열·한글 지표·원자쌍/잔기쌍 단위·키보드 focus·PAE 방향/체인 경계·종료 상태 안내를 맞췄습니다. CPU 합성 데모에서 complex로 바꾸면 데모와 기존 검토를 해제하고 새 전송 동의를 확인합니다.

새 설치의 GUI complex 네 엔진 4/4와 별도 세 다중 체인/사본 CLI 사례를 확인했습니다. 전체 모드의 최종 검증·실패·복구와 한계는 [검증 기록](docs/VALIDATION.md) 및 전달 묶음의 `validation/status.json`을 기준으로 합니다. 기존 릴리스와 계산 원본은 보존합니다.

## 0.4.7 — 2026-10-11

FASTA 이름이 `=`·`+`·`-`·`@`로 시작하면 입력 검토에서 같은 규칙으로 거절합니다.
설정의 `run.analysis_preset`은 문자열 또는 `null`인지 확인하며, 사용자 지정 이름은 유지합니다.

경로 정리는 쉼표·HTML·백틱·한글 뒤의 경로와 `file://`·`/nfs`·`/gpfs`를 처리합니다.
명시한 실행 루트도 사용하며, 오류 원인 설명과 변경 없는 JSON 문자열의 원래 표기를 보존합니다.
PAE/base64·구조 내용·SMILES·무결성 해시·점수는 이 정리의 대상에서 제외합니다.
이는 입력 검토와 표시용 메타데이터 변경으로 GPU 재계산이나 CPU 재채점이 필요하지 않습니다.
이미 발행한 버전과 분석 원본은 보존합니다.

공개 회귀 시험 247개(선택 실행 워크플로와 실제 Chromium 포함)가 통과했습니다.
공개 이력과 작업 폴더의 비밀값 검사에서 검출된 두 항목은 업스트림 소스의 고정 SHA256으로 확인했습니다.

## 0.4.6 — 2026-10-10

두 잔기를 선택하거나 Cα 거리를 측정하는 중에 후보·관측 모델을 바꾸면, 이전 선택의 거리 표시가 새 구조에 적용되지 않도록 고쳤습니다.
같은 모델에서의 선택·거리 측정과 PAE 클릭 화면 이동은 유지합니다. 웹 화면과 새 오프라인 보고서에 적용됩니다.

공개 회귀 시험 164개(실제 Chromium 6개 포함)가 통과했고, 비동기 모델 전환의 새 Node 회귀 8개도 통과했습니다.
분석 입력·점수·좌표·PAE·가중치·엔진 조건은 바뀌지 않았으므로 GPU 재실행이나 CPU 재채점은 필요하지 않습니다.
이 검증은 소프트웨어·브라우저 시험이며 새 GPU 분석을 수행한 것으로 주장하지 않습니다. 이전 릴리스와 분석 원본은 보존합니다.

## 0.4.5 — 2026-10-10

PAE 히트맵의 셀을 클릭하면 해당 두 잔기를 MolStar에서 선택·확대한 뒤 페이지도 뷰어 중앙으로 바로 이동합니다.
후보가 바뀌거나 뷰어가 교체되면 이전 비동기 선택 작업이 페이지를 이동시키지 않습니다.
웹 화면과 새 오프라인 보고서에 같은 동작을 적용했습니다. 기존 HTML·원본·점수·PAE는 보존하며 GPU 재실행이나 CPU 재채점은 필요하지 않습니다.

## 0.4.4 — 2026-10-10

결과 탐색의 MolStar 뷰어 높이를 화면 크기별로 기존의 두 배로 늘렸습니다.

- 뷰어 바로 위의 **표적 선택**·**나노바디 선택**으로 해당 체인을 강조하고 확대합니다.
- 일반 단백질 complex 모드에서는 **기준 체인 선택**·**파트너 선택**으로 표시합니다.
- 저장된 체인 ID와 좌표를 사용하고, 좌표 없는 체인의 선택은 비활성화합니다.
- **전체 구조 보기**·**선택 해제**를 같은 위치에 배치했습니다.
- 화면 크기가 바뀌면 전체 구조 또는 선택한 체인을 새 화면 비율에 맞춥니다.
- README에 공개 IL-6 실제 결과의 뷰어 화면을 추가했습니다.

웹 화면과 새로 생성하는 오프라인 보고서에 적용됩니다. 기존 HTML은 생성 당시 UI를 보존합니다. 분석 로직·점수·입력·모델은 바뀌지 않았으므로 GPU 재실행이나 CPU 재채점은 필요하지 않습니다.

## 0.4.3 — 2026-10-10

NVIDIA 호스트 점검이 실패했을 때 설치기가 아무 출력 없이 종료되는 오류를 고쳤습니다.

- `nvidia-smi -L`의 표준 출력·표준 오류에 기록된 원본 실패 메시지와 종료 코드를 표시합니다.
- GPU를 읽지 못하면 시스템 패키지 설치와 Python 환경 변경 전에 멈추는 동작은 유지합니다.
- 드라이버/라이브러리 불일치 및 설치 완료 전 웹 서버 실행에 관한 안내를 추가했습니다.

드라이버 자체를 바꾸거나 GPU 점검을 우회하지 않습니다. 분석 로직·점수·입력·모델은 v0.4.2와 같아 기존 분석을 다시 계산할 필요는 없습니다. 진행 중인 시험 환경과 발행한 이전 릴리스는 보존합니다.

## 0.4.2 — 2026-10-10

Ubuntu 세부 버전 번호의 설치 제한을 해제했습니다.

- Ubuntu 25.10 등도 버전 번호만으로 차단하지 않고 실제 환경 요구 사항으로 확인합니다.
- Ubuntu·x86_64·glibc 2.34 이상·NVIDIA 드라이버 580 이상·필수 도구 검사와 GPU 잠금·가중치 SHA256 검증은 유지합니다.
- README와 설치 안내를 같은 조건으로 갱신했습니다.

분석 로직·점수 정책·공개 예제·모델 조건은 0.4.1과 같습니다. 기존 분석의 GPU 재실행이나 CPU 재채점은 필요하지 않습니다. 이미 발행한 v0.4.1 파일과 진행 중인 시험 환경은 보존합니다.

## 0.4.1 — 2026-10-10

README에 실제 공개판 화면과 브라우저 실행 안내를 추가했습니다.

- 공개 입력 화면, JSON 업로드, 입력 검토 완료, CPU 데모 결과 화면의 실제 캡처 4장.
- 네 모드별 예제 파일 선택, MSA 전송 동의, 검토·제출·결과 확인 순서.
- 실제 GPU 예제와 합성 CPU 데모의 구분 및 캡처 출처 기록.

분석 로직·점수 정책·예제 서열·엔진 조건은 0.4.0과 같습니다. 기존 분석을 다시 실행할 필요는 없습니다.
새 공개 예제의 GPU 추론 검증 범위도 바뀌지 않았습니다.

## 0.4.0 — 2026-10-10

첫 공개 배포판입니다.

- Ubuntu에서 시스템 준비, Python, 분석 엔진과 모델 설치를 연결하는 설치 명령.
- 단백질 복합체 예측, 나노바디 설계, 후보 비교, 변이 평가의 네 모드.
- 공개 단백질에서 가져온 입력 예제와 출처·서열 해시.
- 인터넷 연결 없이 열 수 있는 결과 HTML과 구조·PAE 다운로드.
- 버전별 소스 ZIP, Python wheel, SHA256 확인 파일.

GPU 계산 성공이나 실험 결합 검증을 설치 완료만으로 판정하지 않습니다.

## 버전 규칙

`MAJOR.MINOR.PATCH`를 사용합니다. 입력/결과 형식의 호환성을 깨는 변경은
MAJOR, 기능 추가는 MINOR, 호환되는 버그 수정은 PATCH에 기록합니다.
발행한 태그와 Release 파일은 바꾸지 않고 새 버전을 발행합니다.
0.x 버전에서도 입력·결과 형식 변경은 이 파일에 명시합니다.
