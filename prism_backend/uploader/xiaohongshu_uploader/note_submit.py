"""Locate the single visible Publish label on the macOS creator editor."""
import asyncio
import json
from pathlib import Path
import subprocess
import sys

FOOTER = ('xhs-publish-btn[is-publish="true"][submit-text="发布"]'
          '[submit-disabled="false"][submit-loading="false"]:visible')


def _recognize(image):
    helper = Path(__file__).with_name("read_publish_label.swift")
    if sys.platform != "darwin" or not helper.is_file():
        raise RuntimeError("此设备无法核实小红书自定义发布按钮，未提交")
    result = subprocess.run(["/usr/bin/swift", str(helper)], input=image, capture_output=True,
                            timeout=20, check=True)
    return json.loads(result.stdout)


async def locate_publish_label(page):
    footer = page.locator(FOOTER)
    await footer.wait_for(timeout=8000)
    await page.wait_for_timeout(500)
    box = await footer.bounding_box()
    # Bound recognition to the action bar so page text cannot be mistaken for a button.
    image = await footer.screenshot(scale="css", timeout=5000)
    candidates = await asyncio.to_thread(_recognize, image)
    if not box or box != await footer.bounding_box():
        raise RuntimeError("小红书操作栏发生变化，未提交")
    hits = []
    for x, y in candidates:
        point = [box["x"] + x * box["width"], box["y"] + y * box["height"]]
        if await footer.evaluate("(host, [x, y]) => document.elementFromPoint(x, y) === host", point):
            hits.append(point)
    if len(hits) != 1:
        raise RuntimeError("无法唯一识别可用的小红书发布按钮，未提交")
    return footer, {"x": hits[0][0] - box["x"], "y": hits[0][1] - box["y"]}
