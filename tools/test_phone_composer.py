"""Exercise the actual web composer in isolated desktop and phone browsers.

Synthetic speech events, real uploads, no microphone, account, or model required.
Run with python -X utf8 tools/test_phone_composer.py
"""
import json
import os
import sys
import threading
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import testhome
import test_terminal_interactive as app
from playwright.sync_api import expect, sync_playwright


SPEECH = """
class TestSpeech {
    get processLocally() { return this.local; }
    set processLocally(value) { this.local = value; }
    start() { window.recognition = this; }
    stop() { this.onend(); }
    emit(text) { this.onresult({results: [Object.assign([{transcript: text}], {isFinal:true})]}); }
}
Object.defineProperty(window, 'SpeechRecognition', {value: TestSpeech, configurable:true});
"""


def check(browser, root, parent, child, local):
    context = browser.new_context(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
    context.add_init_script(SPEECH if local else """
        Object.defineProperty(window, 'SpeechRecognition', {value:undefined});
        Object.defineProperty(window, 'webkitSpeechRecognition', {value:undefined});
    """)
    page = context.new_page()
    errors = []
    page.on('pageerror', lambda e: errors.append(str(e)))
    page.set_default_timeout(9000)
    app.open_chat(page, root, parent)
    page.wait_for_function('() => window.KCH.openAttachmentSheet && window.KCD')
    for width in (320, 390, 768, 1440, 1920, 2560, 390):
        page.set_viewport_size({'width': width, 'height': 844})
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), width
        for selector in ('#attachBtn', '#micBtn', '#sendBtn'):
            expect(page.locator(selector)).to_be_in_viewport()
    entry = page.locator('#input')
    mic = page.locator('#micBtn')
    entry.fill('Please')
    entry.press('End')
    mic.click()
    if local:
        assert page.evaluate('window.recognition.processLocally === true')
        page.evaluate("window.recognition.emit('keep the glass')")
        mic.click()
        expect(entry).to_have_value('Please keep the glass')
        entry.evaluate("el => el.setSelectionRange(7, 11)")
        mic.click()
        page.evaluate("window.recognition.emit('tint')")
        mic.click()
        expect(entry).to_have_value('Please tint the glass')
        entry.evaluate("el => el.setSelectionRange(7, 11)")
        mic.click()
        page.evaluate("window.recognition.onerror({error:'language-not-supported'})")
        assert not page.evaluate('window.KCD.active()')
        expect(entry).to_have_value('Please tint the glass')
        print('PASS successful replacement and failed dictation preserve intended text')
    expect(page.locator('#toast')).to_contain_text('keyboard')
    expect(entry).to_be_focused()
    print('PASS layout, speech and keyboard fallback', browser.browser_type.name)
    entry.fill('Photo draft')
    page.click('#attachBtn')
    page.get_by_text('Reference a file', exact=True).click()
    expect(entry).to_have_value('Photo draft @')
    entry.fill('Photo draft')
    photo = (app.config.APP / 'web' / 'flock-192.png').read_bytes()
    def choose(files):
        page.click('#attachBtn')
        with page.expect_file_chooser() as picker:
            page.get_by_text('Add photos', exact=True).click()
        picker.value.set_files(files)
    image = {'name':'glass.png', 'mimeType':'image/png', 'buffer':photo}
    choose([image, image])
    chips = page.locator('#chips .chip')
    expect(chips).to_have_count(2)
    paths = page.evaluate('window.KCH.S.chips')
    assert len(set(paths)) == 2 and all(Path(p).read_bytes() == photo for p in paths)
    chips.first.locator('button').click()
    expect(chips).to_have_count(1)
    page.evaluate('id => KCH.openChat(id)', child)
    expect(chips).to_have_count(0)
    expect(entry).to_have_value('')
    page.evaluate('id => KCH.openChat(id)', parent)
    expect(chips).to_have_count(1)
    expect(entry).to_have_value('Photo draft')
    choose([{**image, 'buffer':b''}])
    expect(page.locator('#toast')).to_contain_text('15 MB')
    expect(page.locator('#sendBtn')).to_be_enabled()
    def switch_on_upload(route):
        page.evaluate('id => KCH.openChat(id)', child)
        route.continue_()
    page.route('**/attach?*', switch_on_upload, times=1)
    choose([image])
    expect(page.locator('#toast')).to_contain_text('Chat changed')
    expect(chips).to_have_count(0)
    expect(page.locator('#sendBtn')).to_be_enabled()
    print('PASS real photo picker, remove, double upload, empty upload, draft and in-flight isolation')
    if local:
        page.click('#modelBtn')
        page.locator('.m-sheet.open .m-sh-row').filter(has_text='Subagents').first.click()
        page.locator('.m-sub-form [data-name]').fill('Design')
        page.locator('.m-sub-form [data-model]').select_option('local')
        page.locator('.m-sub-form [data-add]').click()
        expect(page.locator('#chatTitle')).to_have_text('Design (Local)')
        thread = page.evaluate('KCH.S.chat')
        assert thread != child and app.store.Chat(thread).meta()['sub_of'] == child
        page.click('#modelBtn')
        page.locator('.m-sheet.open .m-sh-row').filter(has_text='Second model').first.click()
        expect(page.locator('#chatTitle')).to_have_text('Design (Second model)')
        expect(page.locator('#modelName')).to_contain_text('Second model')
        assert page.evaluate('KCH.S.chat') == thread
        assert app.store.Chat(thread).meta()['title'] == 'Design (Second model)'
        assert app.store.Chat(thread).meta()['endpoint'] == 'second'
        assert app.store.Chat(child).meta()['endpoint'] == app.config.get()['endpoint'] == 'local'
        print('PASS same child chat, title updated, original parent and default model unchanged')
        # Simulate a second client creating a grandchild while the root sheet is open.
        page.evaluate('id => KCH.openChat(id)', child)
        page.click('#modelBtn')
        page.locator('.m-sheet.open .m-sh-row').filter(has_text='Subagents').first.click()
        name = page.locator('.m-sub-form [data-name]')
        name.fill('Draft analyst')
        response = page.request.post(f'{root}/api/chats/{thread}/subagents',
                                     headers={'X-Flock-App': '1'}, data={'name':'Lighting','model':'local'})
        assert response.ok, response.text()
        nested = response.json()['id']
        card = page.locator('.m-sheet.open .m-sub-thread').filter(has_text='Lighting')
        expect(card).to_contain_text('under Design')
        expect(name).to_have_value('Draft analyst')
        card.click()
        page.wait_for_function('id => KCH.S.chat === id', arg=nested)
        assert page.evaluate('KCH.S.meta.sub_of') == thread
        print('PASS nested subagent live in root sheet, creation draft retained, direct open')
    assert not errors, errors
    context.close()


def main():
    assert testhome.ok(app.config.DATA)
    app.ROOT = app.config.DATA / 'web-check'
    app.ROOT.mkdir(exist_ok=True)
    parent = app.seed()
    app.config.update(lambda c: c['endpoints'].append(dict(c['endpoints'][0], id='second', name='Second model')))
    child = app.store.create(str(app.ROOT), 'local', title='Other chat').id
    srv = app.server.preview.Server(('127.0.0.1', app.PORT), app.server.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    root = f'http://127.0.0.1:{app.PORT}'
    try:
        with sync_playwright() as pw:
            api = pw.request.new_context(base_url=root)
            manifest = api.get('/static/flock.webmanifest')
            assert manifest.headers['content-type'].startswith('application/manifest+json')
            data = json.loads(manifest.text())
            assert data['start_url'] == '/' and data['display'] == 'standalone'
            for item in data['icons']:
                icon = api.get(item['src']).body()
                assert icon.startswith(b'\x89PNG') and int.from_bytes(icon[16:20], 'big') == int(item['sizes'].split('x')[0])
            api.dispose()
            print('PASS home screen manifest and icons')
            chrome = app.launch(pw)
            check(chrome, root, parent, child, True)
            chrome.close()
            if Path(pw.webkit.executable_path).exists():
                webkit = pw.webkit.launch()
                check(webkit, root, parent, child, False)
                webkit.close()
            else:
                print('SKIP WebKit binary missing')
    finally:
        srv.shutdown()
        srv.server_close()


if __name__ == '__main__':
    main()
