"""Edit a real DOCX in the browser, then check the saved file independently.

Requires Playwright, Chrome and python-docx. No model or personal chat is used.
"""
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import testhome  # noqa: E402
import test_terminal_interactive as app  # noqa: E402
from docx import Document
from playwright.sync_api import expect, sync_playwright


def main():
    assert testhome.ok(app.config.DATA)
    app.ROOT = app.config.DATA / "word-demo"
    app.ROOT.mkdir(exist_ok=True)
    path = app.ROOT / "Brief.docx"
    doc = Document()
    doc.add_paragraph("Doors at 7")
    doc.add_paragraph("The Old Hall", style="Heading 2")
    table = doc.add_table(rows=2, cols=2)
    table.style = "Table Grid"
    table.cell(0, 0).text = "Stage"
    table.cell(1, 0).text = "Main"
    doc.add_paragraph("Check the lights", style="List Bullet")
    doc.save(path)
    chat = app.seed()
    server = app.server.preview.Server(("127.0.0.1", app.PORT), app.server.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as pw:
            browser = app.launch(pw)
            errors = []
            for initial in (True, False):
                page = browser.new_page(viewport={"width": 1600, "height": 950})
                page.on("pageerror", lambda e: errors.append(str(e)))
                app.open_chat(page, f"http://127.0.0.1:{app.PORT}", chat)
                page.wait_for_function("() => window.KCF && document.querySelector('#tree').children.length")
                page.evaluate("p => { KCH.setRight(true); KCF.showPane('files'); return KCF.openFile(p); }", str(path))
                article = page.locator("article.kv-doc")
                expect(article).to_contain_text("Doors at 7" if initial else "Doors at 8")
                expect(article).to_contain_text("The Old Hall")
                if initial:
                    expect(article).to_have_attribute("contenteditable", "true")
                    page.locator('[title="Switch to read-only preview"]').click()
                    expect(article).not_to_have_attribute("contenteditable", "true")
                    page.locator('[title="Edit this Word document"]').click()
                    article.get_by_text("Doors at 7", exact=True).first.click()
                    page.keyboard.press("End")
                    page.keyboard.press("Backspace")
                    page.keyboard.type("8")
                    save = page.locator('[title="Save Word document (Ctrl+S)"]')
                    save.click()
                    expect(save).to_be_disabled()
                    saved = Document(path)
                    assert [p.text for p in saved.paragraphs] == ["Doors at 8", "The Old Hall", "Check the lights"]
                    assert saved.paragraphs[1].style.name == "Heading 2"
                    assert saved.paragraphs[2].style.name == "List Bullet"
                    assert saved.tables[0].cell(1, 0).text == "Main"
                    assert saved.tables[0].style.name == "Table Grid"
                page.close()
            browser.close()
            assert not errors, errors
    finally:
        server.shutdown()
        server.server_close()
    print("PASS Word edit, preview, save, heading, list, table and fresh reopen")


if __name__ == "__main__":
    main()
