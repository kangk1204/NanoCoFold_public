# 저장된 구조 비교 · Comparing saved structures

## 1. 결과에서 바로 비교하기

1. **결과 탐색**에서 분석을 열고 후보를 선택합니다.
2. 서열 아래 **구조 비교**를 펼칩니다. 먼저 **저장 구조 비교**를 누르면 같은 분석에서 표적과 후보 서열이 같은 모델이 모입니다.
3. 실험 구조가 있으면 **참조 파일 또는 설정 열기**에서 PDB 또는 mmCIF를 고릅니다. 여러 파일을 함께 열 수 있습니다. 온라인에서는 **PDB ID**로 조회할 수도 있습니다. RCSB에 ID만 보냅니다.
4. 같은 서열의 체인이 여러 개면 원본 체인 이름을 지정합니다. **저장 구조 비교**를 누릅니다.
5. **3D 겹쳐 보기**에서 예측을 최대 네 개까지 선택합니다. 색상 아래의 체크를 켜고 끄며 위치를 확인하세요. 현재 각도는 **고해상도 PNG**로 저장합니다.

**막단백질**을 선택하면 막관통 구간과 세포 밖 말단을 입력할 수 있습니다. 위치는 예측에 사용한 표적의 첫 잔기부터 1로 셉니다. 관심 잔기를 비워 두면 저장된 결합 부위를 사용합니다. 막 경계를 나타내는 DUM 원자가 있는 방향 정렬 파일은 경계와 방향을 확인한 뒤 해당 항목을 체크하세요.

**설정 저장**으로 만든 `structure_settings.json`에는 참조 좌표도 들어 있습니다. 입력 화면에서 미리 준비한 설정은 결과 화면에서 이 파일을 다시 열어 적용하세요. 설정은 예측이나 선별에 사용하지 않습니다. **비교 Excel**은 참조 비교와 모델 간 차이를 두 시트에 저장합니다. **비교 JSON**은 좌표 해시와 대응표를 포함합니다. 예전 HTML 파일은 보존됩니다. 새 화면으로 보려면 업데이트한 앱에서 원래 결과를 열고 HTML을 다시 내보내세요.

## 2. 표 읽기

막 방향을 확인한 참조를 쓰면 **막과의 위치**에 CDR이 닿은 관심 잔기와 그중 막 바깥에서 닿은 잔기가 나란히 표시됩니다. 막 안에 놓인 VHH 잔기 수도 확인하세요. 위치는 각 잔기의 Cα를 기준으로 봅니다. **막 옆에서 보기**를 누르면 막 바깥이 위쪽으로 돌아옵니다.

같은 표적 잔기에 CDR 잔기 두 개가 닿으면 위치는 한 곳, 접촉은 두 쌍입니다. Excel과 JSON에도 막 바깥에서 닿은 위치가 표시됩니다. ‘없음’은 해당 접촉이 0개라는 뜻이고, ‘미평가’는 계산에 필요한 정보가 부족하다는 뜻입니다.

| 항목 | 의미 |
| --- | --- |
| 표적·관심 부위·VHH RMSD | 대응하는 표적 Cα를 겹친 뒤 각 부위의 위치 차이를 Å으로 표시합니다. 작을수록 가깝습니다. |
| 표적 접촉 위치 회복률 | 참조의 상대 체인과 접촉한 표적 잔기 중 예측에서도 접촉하는 비율입니다. VHH가 다르면 참조 상대 체인을 직접 지정해야 합니다. |
| 접촉 회복률과 DockQ | 표적과 VHH의 동일성이 확인될 때만 계산합니다. 접촉 회복률은 참조 잔기 쌍 중 예측에서 다시 나타난 비율입니다. |
| CDR 쌍 비율 | 전체 접촉 잔기 쌍 중 CDR과 접촉한 쌍의 비율입니다. 표면적 비율과 단위가 다릅니다. |
| 같은 서열의 예측 간 차이 | 같은 표적과 VHH를 다른 엔진 또는 Seed로 예측했을 때의 차이입니다. Seed는 예측에 쓰는 난수의 시작값입니다. |
| 설정값 | 실행 설정에만 남은 Seed입니다. 비교 JSON에는 configuredSeed에 저장하며 모델에서 확인한 seed는 비워 둡니다. |
| 미평가 | 필요한 좌표·체인·CDR 기록·막 방향 중 해당 정보가 없거나 대응이 불분명합니다. |
| ◆ | 같은 참조에 대해 지표별로 가장 가까운 값입니다. 모델을 새로 선별하거나 순위를 바꾸지 않습니다. |

## 3. English quick guide

With an oriented reference, **Position relative to the membrane** lists sites touched by CDRs, the subset with both Cα atoms outside the membrane, and the number of VHH Cα atoms inside. **Membrane side view** restores the exterior at the top. Two CDR residues touching the same site give one position and two pairs. Excel and JSON include the exterior positions. An empty list means no such contacts. A null value means the contact could not be assessed.

Open **Results**, select a candidate and expand **Compare structures**. Click **Compare saved structures** to compare predictions of the same target and VHH within that result. Optionally select one or more local PDB/mmCIF files or look up a PDB ID online. Choose the reference chains when a sequence occurs more than once. Click **Compare saved structures** again and then **Overlay in 3D**. Select up to four predictions. Export a high-resolution PNG, a two-sheet Excel workbook or the assessment JSON.

The optional input panel exports a local settings file that includes the selected reference coordinates. Open that file in Results to apply it. Only an explicit PDB lookup sends the ID to RCSB. An offline report reads local files only. After upgrading, export a new copy of older reports to use the comparison panel.

A “Configured” Seed comes from the run settings. In comparison JSON it appears in configuredSeed, with seed left null.

## 4. Calculation details

- All distances use the saved display coordinates in Å. Predicted sequences must match the recorded chains. An ambiguous target requires an explicit chain. Terminally truncated reference fragments can support a target-only comparison. Matching the complete declared sequence and mapping the observed residues is required for native-complex metrics. A file without a polymer sequence uses its observed sequence. A missing observation, invalid coordinate or unsupported comparison remains unassessed.
- Target, VHH and site Cα RMSD use the same target fit. Site RMSD requires every requested position. The separate transmembrane RMSD uses a fit to that span. NMR members stay separate. The ensemble summary shows median, range and count per prediction and reference.
- A residue pair counts once when a heavy-atom distance is at most 5 Å. The predicted CDR fraction uses the recorded CDR1–3 ranges. Contact Jaccard compares sets of contacted target positions. See [Basu and Wallner, DockQ](https://doi.org/10.1371/journal.pone.0161879) for the native-complex metric. The implementation uses mapped residues, a 10 Å native interface, N/CA/C/O backbone atoms, the longer mapped partner as receptor and the original 1.5 Å and 8.5 Å scales.
- The membrane panel uses 1-based predicted target positions. The helical count uses backbone torsions from −100° through −35° for φ and −80° through −5° for ψ. Exterior and interior sequence segments follow the user-supplied topology. Spatial counts additionally require an explicitly confirmed orientation, two DUM O/N boundary planes perpendicular to z, mapped span endpoints on opposite sides, and a span fit. Intrusion counts VHH Cα atoms between those planes. Spatial CDR–site pairs require both Cα positions on the exterior side.
- Comparison uses CPU only. The screen keeps original scores, FASTA, decisions and job identity. Engine agreement describes consistency. It does not measure experimental binding.

## 5. Optional local batch check

With Node.js 22 or newer, run from the source folder. Use a new output directory. Replace CANDIDATE with the exact stored ID. A dash in place of the settings file compares predictions without a reference.

```sh
node scripts/assess_saved_structures.mjs report.html CANDIDATE structure_settings.json output-check
```

A repeated command verifies the task and output digests before reusing a completed assessment. A changed input, settings file or prior output requires a new output directory. The script reads the embedded JSON, never executes the supplied HTML, and writes `structure_assessment.json` and its SHA-256 separately.
