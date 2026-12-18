"""Both meal entry points submit one ordered batch (HUD-575).

Run with --playwright for an offline browser test using Playwright Chromium.
The browser renders the real components against synthetic API responses.
"""
from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
DASHBOARD = ROOT / "src/pages/Dashboard.tsx"
MODAL = ROOT / "src/components/food/FoodEstimateModal.tsx"


def test_wiring():
    for path in (DASHBOARD, MODAL):
        source = path.read_text()
        assert "<FoodPhotos {...photos.picker}" in source, path
        assert "images: imageFiles.length" in source and "? imageFiles : undefined" in source, path
        assert "photo_ids:" in source and "estimation.photo_ids" in source, path
    assert 'accept="image/*" multiple' in (ROOT / "src/components/food/FoodPhotos.tsx").read_text()


BUNDLE = """
const fs = require('fs')
require('esbuild').build({
  stdin: {resolveDir: process.cwd(), loader: 'tsx', contents: `
    import {createRoot} from 'react-dom/client'
    import {MemoryRouter} from 'react-router-dom'
    import {QueryClient, QueryClientProvider} from '@tanstack/react-query'
    import {FoodLogSection} from './src/pages/Dashboard'
    import {FoodEstimateModal} from './src/components/food/FoodEstimateModal'
    createRoot(document.getElementById('root')).render(
      <MemoryRouter><QueryClientProvider client={new QueryClient()}>
        {location.pathname === '/dashboard' ? <FoodLogSection/> :
          <FoodEstimateModal meal="lunch" date="2020-03-01" onClose={() => {}}/>}
      </QueryClientProvider></MemoryRouter>)
  `},
  bundle: true, jsx: 'automatic', outfile: process.argv[1],
  define: {'import.meta.env': '{}', 'process.env.NODE_ENV': '"production"'},
  plugins: [{name: 'expose-card', setup(build) {
    build.onLoad({filter: /Dashboard[.]tsx$/}, args => ({
      loader: 'tsx', contents: fs.readFileSync(args.path, 'utf8') + '\\nexport {FoodLogSection}'
    }))
  }}]
})
"""


def exercise(page, bundle, screen):
    uploaded, saved = [], []

    def respond(route):
        req = route.request
        if req.resource_type == "document":
            return route.fulfill(content_type="text/html", body='<div id="root"></div>')
        if req.url.endswith("/estimate"):
            uploaded.extend(re.findall(rb'filename="(.*?)"', req.post_data_buffer))
            return route.fulfill(json={"food_name": "Test meal", "confidence": "medium", "quantity": 1,
                                       "per_unit": {"calories": 200}, "photo_ids": [41, 42, 43, 44]})
        if req.url.endswith("/log") and req.method == "POST":
            saved.append(req.post_data_json)
        return route.fulfill(json={})

    def photo(i):
        return {"name": f"{i}.png", "mimeType": "image/png", "buffer": b"fixture"}

    page.route("**/*", respond)
    page.goto("http://localhost/" + screen)
    page.add_script_tag(path=bundle)
    if screen == "dashboard":
        page.get_by_role("button", name="Add food").click()
    picker = page.locator("input[type=file]")
    picker.set_input_files([photo(1), photo(2)])
    picker.set_input_files(photo(3))
    page.get_by_role("button", name="Remove photo 2").click()
    page.evaluate("""() => {
      for (const [type, index] of [['paste', 4], ['drop', 5]]) {
        const data = new DataTransfer()
        data.items.add(new File(['fixture'], index + '.png', {type: 'image/png'}))
        document.querySelector('input[type=file]').dispatchEvent(type === 'paste'
          ? new ClipboardEvent('paste', {bubbles: true, clipboardData: data})
          : new DragEvent('drop', {bubbles: true, dataTransfer: data}))
      }
    }""")
    page.get_by_text("4 photos · one meal").wait_for()
    page.get_by_role("button", name="Estimate Nutrition").click()
    with page.expect_response("**/api/food/log"):
        page.get_by_role("button", name="Add to Log").click()
    assert uploaded == [b"1.png", b"3.png", b"4.png", b"5.png"], uploaded
    assert saved[0]["photo_ids"] == [41, 42, 43, 44], saved
    print(screen, "passed")


def browser_test():
    from playwright.sync_api import sync_playwright
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        bundle = str(Path(tmp) / "bundle.js")
        subprocess.run(["node", "-e", BUNDLE, bundle], cwd=ROOT, check=True)
        browser = pw.chromium.launch()
        for screen in ("dashboard", "modal"):
            page = browser.new_page(viewport={"width": 390, "height": 844})
            exercise(page, bundle, screen)
            page.close()
        browser.close()


def _run():
    test_wiring()
    if "--playwright" in sys.argv:
        browser_test()
    print("all passed")


if __name__ == "__main__":
    _run()
