"""可选的离线浏览器回归。传入本机浏览器可播放、至少 4.5 秒的 MP4。

python tests/browser_studio_ui.py --video /path/to/sample.mp4 [--channel chrome]
只在临时目录中生成演示页面，不改作品、投票、读取剪贴板或联网。
"""
import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def command(*args, code=0):
    result = subprocess.run([sys.executable, "-B", "-X", "utf8", *args], cwd=ROOT, timeout=30,
                            capture_output=True, encoding="utf-8", check=False)
    assert result.returncode == code, result.stdout + result.stderr


def samples(tmp, video):
    from scripts import blind_review, commerce_media, dual_review, media_report

    def write(path, content):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
        return path

    drama = tmp / "剧集 & 测试"
    command("scripts/studio.py", "init", drama, "--episodes", "3")
    command("scripts/studio.py", "board", drama, "--check", code=1)
    shots = tmp / "07_分镜"
    (shots / "第10集").mkdir(parents=True)
    folder = shots / "第2集"
    for name in ("成片/整片 #2 & 50%.mp4", "视频段/段02_v003.mp4", "视频段/段10_v001.mp4"):
        (folder / name).parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(video, folder / name)
    command("scripts/dual_review.py", shots, "--all", code=1)

    # 相同视频的两个匿名副本仅用于测同步，不建真实盲评。
    pair = "f" * 32
    names = blind_review._names(pair, [{"artifact": "A.mp4"}, {"artifact": "B.mp4"}])
    for name in names:
        shutil.copyfile(video, tmp / name)
    blind = write(tmp / "blind.html", blind_review._page(pair, names))

    # 两种定位都用临时展示数据，不调用测量、渲染或签发收据。
    point = {"frame": 25, "time": 1.0, "score": 0.25}
    report = {
        "source": {"path": names[0], "sha256": "演示"},
        "signals": {"video": {"width": 1280, "height": 720, "duration": 4.5, "fps": 24, "frames": 108},
                    "audio": {"present": False}},
        "semantics": {"status": "checked", "evidence": [
            {"label": "演示区", "kind": "text", "effective_roi": [.1, .2, .7, .8], "mean": .25, "worst": point,
             "frames": [dict(point, frame=1, time=0), point]}]},
        "findings": [{"level": "WARN", "rule": "示例", "msg": "画面", "start": .5, "fix": "暂停回看"}],
        "ok": True, "summary": {"fail": 0, "warn": 1}}
    qc = write(tmp / "_eval/media/example/index.html", media_report.render(report, "示例"))
    edit = {"sku_id": "交互演示", "render_sha256": pair * 2, "frames": 108, "audio_master": None,
            "originals": {}, "sources": {"测试": {"role": "capture", "path": names[0]}}, "evidence": {},
            "segments": [{"shot_number": str(i + 1), "output_start_frame": 36 * i, "output_end_frame": 36 * (i + 1),
                          "start_frame": 36 * i, "end_frame": 36 * (i + 1), "source": "capture", "asset_id": "测试",
                          "price_text": "示例报价" if i == 1 else "", "proof_group": "", "claim_ids": [],
                          "purpose": "核对", "visual": "", "spoken": "", "subtitle": ""} for i in range(3)]}
    paths = commerce_media._paths(edit["render_sha256"])
    shop = write(tmp / paths["review"], commerce_media._page(edit, paths))
    (tmp / paths["artifact"]).parent.mkdir(parents=True)
    shutil.copyfile(video, tmp / paths["artifact"])
    return {"board": drama / "02_项目文档/.studio/board.html", "index": shots / "审核" / dual_review.INDEX_NAME,
            "dual": folder / "审核" / dual_review.OUT_NAME, "blind": blind, "qc": qc, "shop": shop}


def check(browser, paths):
    from playwright.sync_api import expect

    page = browser.new_page(offline=True, locale="zh-CN")
    page.set_default_timeout(6000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("request", lambda req: errors.append(req.url) if not req.url.startswith("file:") else None)
    for name, path in paths.items():
        page.goto(path.as_uri())
        for width in (320, 390, 768, 1024, 1440):
            page.set_viewport_size({"width": width, "height": 850})
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth"), (name, width)
        for player in page.locator("video").all():
            expect(player).to_have_js_property("error", None)
            expect(player).to_have_js_property("seeking", False)
            assert player.evaluate("v=>v.duration>=4.5"), "样片不可播放或不足 4.5 秒"

    page.goto(paths["board"].as_uri())
    page.locator(".eyebrow a").focus()
    page.keyboard.press("Enter")
    expect(page.locator(".issues li:target")).to_be_visible()
    page.locator(".issues li:target .jump-links a").last.click()
    expect(page.locator("tr.ep:target .clear")).to_be_visible()
    page.locator("tr.ep:target .clear").click()
    assert page.url.endswith("#episodes")

    page.goto(paths["index"].as_uri())
    page.locator("label[for=gaps]").click()
    expect(page.locator("li:visible")).to_have_count(1)
    page.locator("label[for=gaps]").click()
    page.get_by_text("第2集", exact=True).click()
    expect(page).to_have_url(paths["dual"].as_uri())
    expect(page.locator("video")).to_have_count(1)
    page.locator(".boxes:visible label").first.click()
    expect(page.locator("#count")).to_have_text("1 / 6")
    page.locator("#find").fill("段10")
    page.keyboard.press("Shift+ArrowRight")
    expect(page.locator("#current")).to_contain_text("整片")
    page.click("#next")
    expect(page.locator("#current")).to_have_text("段10_v001.mp4")
    expect(page.locator("#count")).to_have_text("0 / 5")
    address = page.locator(".clip[aria-current]").evaluate("a=>a.href")
    expect(page.locator("video")).to_have_js_property("currentSrc", address)
    expect(page.locator("video")).to_have_js_property("error", None)
    page.click("#reset")
    page.locator(".clip").first.click()
    expect(page.locator("#count")).to_have_text("1 / 6")
    page.reload()
    expect(page.locator("#count")).to_have_text("0 / 6")

    page.goto(paths["blind"].as_uri())
    page.select_option("#sound", "1")
    page.select_option("#speed", "0.75")
    page.click("#play")
    expect(page.locator("#info")).to_contain_text("同步播放中")
    assert page.locator("video").evaluate_all("vs=>vs[0].muted&&!vs[1].muted&&vs.every(v=>v.playbackRate===.75)")
    page.click("#stop")
    page.locator("#position").fill("1.77")
    assert page.locator("video").evaluate_all("vs=>vs.every(v=>v.paused && Math.abs(v.currentTime-1.77)<.02)")
    # 模拟 B 的可比区间先结束，两边都应停在共同末点，继续对照时从头播放。
    page.locator("video").last.evaluate("v=>Object.defineProperty(v,'duration',{value:2.2})")
    page.click("#play")
    expect(page.locator("#info")).to_contain_text("共同末点")
    assert page.locator("video").evaluate_all("vs=>vs.every(v=>v.paused && Math.abs(v.currentTime-2.2)<.01)")
    page.click("#play")
    expect(page.locator("#info")).to_contain_text("同步播放中")
    assert page.locator("video").evaluate_all("vs=>vs.every(v=>v.currentTime<1)")
    page.click("#stop")
    page.click('[data-choice="tie"]')
    assert page.locator("#vote").input_value().endswith(" --choice tie")
    page.evaluate("Object.defineProperty(navigator,'clipboard',{value:{writeText:()=>Promise.reject()}})")
    page.click("#copy")
    expect(page.locator("#selection")).to_contain_text("手动复制")
    page.evaluate("()=>{document.querySelectorAll('video')[1].play=()=>Promise.reject()}")
    page.click("#replay")
    expect(page.locator("#info.error")).to_be_visible()
    assert page.locator("video").evaluate_all("vs=>vs.every(v=>v.paused)")

    page.goto(paths["qc"].as_uri())
    page.click("#next")
    expect(page.locator("#cursor")).to_contain_text("已定位 · 0.500s")
    page.click("#next")
    expect(page.locator("#roi")).to_be_visible()
    page.click("#region")
    expect(page.locator("#roi")).to_be_hidden()
    page.click("#region")
    expect(page.locator("#roi")).to_be_visible()
    page.locator("#clip").evaluate("v=>v.currentTime=2")
    expect(page.locator("#roi")).to_be_hidden()

    page.goto(paths["shop"].as_uri())
    page.select_option("#filter", "price")
    expect(page.locator("article:visible")).to_have_count(1)
    page.click("#next")
    expect(page.locator("#feedback")).to_contain_text("单镜回看")
    page.locator("#movie").evaluate("v=>v.dispatchEvent(new Event('ended'))")
    expect(page.locator("#feedback")).to_contain_text("已播完")
    assert page.locator("#movie").evaluate("v=>v.paused && v.currentTime>2.95 && v.currentTime<3")
    page.click("#all")
    expect(page.locator("#feedback")).to_contain_text("整片回看")
    page.locator("#movie").evaluate("v=>{v.pause();v.currentTime=3.5}")
    expect(page.locator("#locate")).to_contain_text("镜 3")
    page.click("#locate")
    expect(page.locator("#filter")).to_have_value("all")
    page.click("#shot-3 button")
    expect(page.locator("#feedback")).to_contain_text("镜 3 已播完")
    assert page.locator("#movie").evaluate("v=>v.paused && 4.45<v.currentTime && v.currentTime<4.5")
    assert not errors, errors
    page.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--video", type=Path, required=True)
    parser.add_argument("--channel", choices=["chrome", "msedge"])
    args = parser.parse_args()
    if not __debug__ or not args.video.is_file() or args.video.suffix.lower() != ".mp4":
        parser.error("请使用未关闭断言的 Python，提供可播放的本地 MP4")
    from playwright.sync_api import sync_playwright

    sys.path.insert(0, str(ROOT))
    with tempfile.TemporaryDirectory() as temp, sync_playwright() as pw:
        paths = samples(Path(temp).resolve(), args.video)
        browser = pw.chromium.launch(headless=True, channel=args.channel)
        try:
            check(browser, paths)
            print(f"PASS · {args.channel or 'chromium'} {browser.version} · {len(paths)} 页 · 5 种宽度")
        finally:
            browser.close()


if __name__ == "__main__":
    main()
