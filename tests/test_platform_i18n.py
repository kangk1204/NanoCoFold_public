"""Both locales are real UI paths; sequences, IDs and saved data stay unchanged."""
import os
import re
import subprocess
from pathlib import Path

import pytest
from test_supplied_html_boot import supplied_server  # real supplied package, no replacement page

ROOT = Path(__file__).resolve().parents[1]


def test_readme_install_commands_match_in_both_languages():
    texts = [(ROOT / name).read_text() for name in ('README.md', 'README.ko.md')]
    assert 'English' in texts[0].splitlines()[2] and '[한국어](README.ko.md)' in texts[0]
    assert '[English](README.md)' in texts[1]
    assert re.findall(r'```bash\n(.*?)```', texts[0], re.S) == re.findall(r'```bash\n(.*?)```', texts[1], re.S)


def test_actual_translator_preserves_user_data_and_logs():
    subprocess.run(['node', '--test', str(ROOT / 'tests/platform_i18n_contract.mjs'),
                    str(ROOT / 'tests/final_review_i18n_scope_contract.mjs')], check=True, capture_output=True)


@pytest.mark.skipif(os.environ.get('NANOCOFOLD_BROWSER_TEST') != '1', reason='Real Chromium release gate')
@pytest.mark.parametrize("mode,title", [("complex","Predict protein complexes"),("design","Design new nanobodies"),("screen","Compare existing nanobodies"),("mature","Evaluate nanobody variants")])
def test_english_browser_korean_toggle_persistence_and_input_integrity(supplied_server, mode, title):
    from playwright.sync_api import expect, sync_playwright
    _, url = supplied_server
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=['--enable-unsafe-swiftshader'])
        page = browser.new_page(); errors = []; submitted = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.on('request', lambda r: submitted.append(r.url) if r.method == 'POST' and any(path in r.url for path in ('/api/jobs','/api/diagnostics','/api/environment/check')) else None)
        page.goto(url)
        expect(page.locator('body')).to_have_attribute('data-startup', 'ready')
        expect(page.locator('html')).to_have_attribute('lang', 'en')
        expect(page.locator('#view-input > p.next-step')).to_have_text('Choose an analysis purpose.')
        page.get_by_role('button', name=title+' · Enter input', exact=True).click()
        page.get_by_role('button', name='Load public example for this purpose', exact=True).click()
        expect(page.locator('#tutorial-status')).to_have_text('Public input loaded. Computation has not started.')
        input_guidance = {
            'complex': ('Check the full sequences, chain order, and copy counts.', '단백질별 전체 서열·체인 순서·사본 수를 확인하세요.'),
            'design': ('Enter the target sequence or structure and set the hotspots.', '표적 서열 또는 구조를 넣고 결합 부위를 설정하세요.'),
            'screen': ('Enter the target and the VHH sequences to compare.', '표적과 비교할 VHH 서열을 입력하세요.'),
            'mature': ('Enter the target and WT VHH sequences. Set the variant count and mutation region in the next step.', '표적과 WT VHH 서열을 입력하세요. 다음 단계에서 변이 수와 치환 구간을 설정합니다.'),
        }
        expect(page.locator('#view-input > p.next-step')).to_have_text(input_guidance[mode][0])
        field = '#complex-fasta' if mode == 'complex' else '#target-fasta'
        fasta = page.locator(field).input_value()
        page.locator('#job-name').fill("완료_나노바디2(A3);O'Neil")
        page.locator('#language-select').select_option('ko')
        expect(page.get_by_role('button', name='입력 확인 후 다음', exact=True)).to_be_visible()
        expect(page.locator('#view-input > p.next-step')).to_have_text(input_guidance[mode][1])
        assert page.locator(field).input_value() == fasta
        if mode == 'complex':
            expect(page.locator('#novice-complex-copies input')).to_have_count(2)
            expect(page.locator('#complex-copies-0')).to_have_value('1')
            expect(page.locator('#complex-copies-1')).to_have_value('1')
        assert page.locator('#job-name').input_value() == "완료_나노바디2(A3);O'Neil"
        page.locator('#language-select').select_option('en')
        page.get_by_role('button', name='Review input & continue', exact=True).click()
        expect(page.locator('.novice-heading')).to_contain_text('Run settings')
        expect(page.locator('#view-input > p.next-step')).to_contain_text('planned model count')
        page.get_by_role('button', name='Review settings & continue', exact=True).click()
        expect(page.locator('#novice-blocker')).to_contain_text('approve sequence transfer once')
        page.locator('#language-select').select_option('ko')
        expect(page.locator('#novice-blocker')).to_contain_text('동의')
        page.locator('#novice-consent').check()
        expect(page.locator('#novice-consent')).to_be_enabled()
        page.get_by_role('button', name='조건 확인 후 다음', exact=True).click()
        expect(page.locator('#view-input > p.next-step')).to_have_text('입력 확인 후 적용 조건을 검토하고 분석 실행을 누르세요.')
        page.locator('#language-select').select_option('en')
        expect(page.locator('#view-input > p.next-step')).to_have_text('Check the input, review the settings, then select Run analysis.')
        expect(page.locator('#novice-consent')).to_be_checked()
        page.locator('#language-select').select_option('ko')
        page.reload(); expect(page.locator('html')).to_have_attribute('lang', 'ko')
        expect(page.locator('body')).to_have_attribute('data-startup', 'ready')
        assert errors == [] and submitted == []
        page.goto(url.replace('/#access=', '/?lang=en#access=')); expect(page.locator('html')).to_have_attribute('lang', 'en')
        browser.close()


@pytest.mark.skipif(os.environ.get('NANOCOFOLD_BROWSER_TEST') != '1', reason='Real Chromium release gate')
def test_offline_toggle_preserves_structure_observation_user_id_and_numeric_arrays(tmp_path):
    import json
    import numpy as np
    from nanocofold import mock
    from nanocofold.platform.results import ResultReader
    from playwright.sync_api import expect, sync_playwright
    run = tmp_path / 'run'; (run / '03_score').mkdir(parents=True)
    rows = []
    for index, name in enumerate(['완료', "나노바디2(A3);O'Neil"]):
        coord = f'model_{index}.cif'
        mock.write_cif(mock.build_complex_structure('ACDEFGHIKL','ACCDEFGHIK',[],seed=42+index),run/coord)
        np.savez(run/f'pae_model_{index}.npz',pae=np.arange(400,dtype=float).reshape(20,20)/20)
        rows.append(f'"{name}",ACCDEFGHIK,{coord},A,B,colabfold,{0.4-index*.1},{(.2,.9)[index]},selected_target_binder_pair,false')
    (run/'run_config.yaml').write_text('run:\n  mode: screen\n  mock: true\n')
    (run/'run_state.json').write_text('{"phases":{"final":{}}}')
    (run/'03_score/scored_candidates.csv').write_text('design_id,sequence,cif_path,target_chain,binder_chain,predictor_engine,ipsae,iptm,iptm_scope,final_eligible\n'+'\n'.join(rows)+'\n')
    report=tmp_path/'report.html'; report.write_bytes(ResultReader(run).export('html')[0])
    with sync_playwright() as pw:
        browser=pw.chromium.launch(args=['--enable-unsafe-swiftshader'])
        page=browser.new_page(); errors=[]; external=[]
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.route('http**/*',lambda route:(external.append(route.request.url),route.abort()))
        page.goto(report.as_uri())
        page.wait_for_function('()=>Boolean(state.viewer?.viewer.plugin.canvas3d)',timeout=30000)
        expect(page.locator('html')).to_have_attribute('lang','en')
        expect(page.locator('#candidate-title')).to_have_text('완료')
        assert page.locator('#distribution').evaluate('(node)=>node.data.map(trace=>trace.y)') == [[0.2]]
        assert page.locator('#distribution').evaluate('(node)=>node.layout.xaxis.ticktext') == ['Condition 1']
        page.locator('#select-result-target').click()
        page.wait_for_function('()=>state.viewer.selectedLabels?.length>0')
        snapshot='''()=>JSON.stringify({data:document.getElementById('result-data').textContent,
          structure:state.structure.content,request:state.structureRequest,candidate:state.candidate.candidate_id,
          observation:document.getElementById('observation-select').value,
          residues:state.viewer.selectedLabels,chains:[...document.querySelectorAll('[data-layer]')].map(e=>[e.dataset.layer,e.checked]),
          pae:document.getElementById('pae').data.map(d=>d.z),
          distribution:document.getElementById('distribution').data.map(d=>d.y)})'''
        # These are owned explanations, not IDs, sequences, or raw receipt JSON.
        assert page.locator('#cdr-actions').inner_text() == 'No saved verifiable CDR numbering is available.'
        assert page.locator('#candidate-detail .warning').evaluate_all('nodes=>nodes.every(n=>!/[가-힣]/.test(n.textContent))')
        assert page.locator('#structure-details > p').evaluate_all('nodes=>nodes.every(n=>!/[가-힣]/.test(n.textContent))')
        english_names=page.locator('#distribution').evaluate('(node)=>node.data.map(trace=>trace.name)')
        assert english_names == ['engine / seed=Not evaluated / MSA=Not recorded / restraint=Not evaluated']
        before=page.evaluate(snapshot)
        page.locator('#language-select').select_option('ko')
        expect(page.locator('#structure-note')).to_contain_text('체인')
        expect(page.locator('#candidate-title')).to_have_text('완료')
        assert page.evaluate(snapshot)==before
        assert page.locator('#distribution').evaluate('(node)=>node.data.map(trace=>trace.name)') == ['engine / seed=미평가 / MSA=미기록 / restraint=미평가']
        assert page.locator('#distribution').evaluate('(node)=>node.layout.xaxis.ticktext') == ['조건 1']
        page.locator('#language-select').select_option('en')
        expect(page.locator('#candidate-title')).to_have_text('완료')
        assert page.evaluate(snapshot)==before
        assert page.locator('#distribution').evaluate('(node)=>node.data.map(trace=>trace.name)') == english_names
        page.locator('#candidate-table tbody tr').filter(has_text="나노바디2(A3);O'Neil").locator("button").click()
        expect(page.locator('#candidate-title')).to_have_text("나노바디2(A3);O'Neil")
        assert page.locator('#distribution').evaluate('(node)=>node.data.map(trace=>trace.y)') == [[0.9]]
        page.locator('#language-select').select_option('ko')
        page.locator('#language-select').select_option('en')
        assert page.locator('#distribution').evaluate('(node)=>node.data.map(trace=>trace.y)') == [[0.9]]
        page.wait_for_function("()=>state.structure?.candidate_id===state.candidate?.candidate_id&&state.viewer?.data===state.structure&&document.getElementById('pae').data?.[0]?.z?.length===20")
        selected=page.evaluate(snapshot)
        for width in [1400,390]:
            page.set_viewport_size({'width':width,'height':960})
            for language in ['ko','en']:
                page.locator('#language-select').select_option(language)
                assert page.evaluate(snapshot)==selected
                assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+2')
                for identifier in ['plot-x','plot-y']:
                    assert page.locator('#'+identifier).evaluate('node=>{const label=document.querySelector(`label[for="${node.id}"]`);return label.getBoundingClientRect().bottom<=node.getBoundingClientRect().top+1;}')
        assert errors==[] and external==[]
        browser.close()
