"""Capture the frames for the frontend demo video.

Opens the app in a real Chrome window and waits for you to sign in --
credentials are never read, typed or stored by this script. Once it sees
the dashboard it drives the walkthrough itself and writes one PNG per
step plus a steps.json describing the annotations.

    py -3.13 scripts/record_demo.py

Then run scripts/make_video.py to annotate and encode.
"""

from __future__ import annotations

import json
import pathlib
import sys

from playwright.sync_api import Page, TimeoutError as PwTimeout, sync_playwright


BASE = "http://localhost:3000"

OUT = pathlib.Path("docs/demo_frames")

WIDTH, HEIGHT = 1280, 800

SIGN_IN_TIMEOUT_MS = 5 * 60 * 1000


# ============================================================
# WALKTHROUGH
# ============================================================
#
# Each step: a title, a caption, and an action that leaves the page in
# the state to capture. `tab` clicks a campaign tab by its label.

STEPS: list[dict] = [
    {
        "id": "dashboard",
        "title": "Campaigns",
        "caption": "Every campaign the signed-in profile owns, with live ICP and company counts.",
        "go": "dashboard",
    },
    {
        "id": "overview",
        "title": "Campaign overview",
        "caption": "The funnel in order: companies to ICPs to evaluated, qualified, researched, contacted.",
        "go": "campaign",
    },
    {
        "id": "companies",
        "title": "Target companies",
        "caption": "Agents only look for people inside the companies selected here. Nothing runs until one is.",
        "tab": "Companies",
    },
    {
        "id": "icps",
        "title": "Ideal customer profiles",
        "caption": "Each ICP is scored independently. A campaign must keep at least one.",
        "tab": "ICPs",
    },
    {
        "id": "prospects",
        "title": "Prospects",
        "caption": "Score, decision and pipeline state for everyone found at the target companies.",
        "tab": "Prospects",
    },
    {
        "id": "prospect-open",
        "title": "Why the agent decided that",
        "caption": "Expanding a prospect shows the ICP reasoning, research, strategy and follow-up plan.",
        "expand_first_prospect": True,
    },
    {
        "id": "agents",
        "title": "The pipeline",
        "caption": "Pick the stages to run. Outreach is the only one that contacts a person, and is off by default.",
        "tab": "Agents",
    },
    {
        "id": "knowledge",
        "title": "Campaign knowledge",
        "caption": "Documents are chunked and embedded here; Test retrieval runs the agents' own vector search.",
        "tab": "Knowledge",
    },
    {
        "id": "conversations",
        "title": "Conversations",
        "caption": "Threads with each prospect, and the agent's read on every inbound reply.",
        "tab": "Conversations",
    },
    {
        "id": "activity",
        "title": "Activity",
        "caption": "Every agent run with its status, model and latency, plus the outreach and follow-up queues.",
        "tab": "Activity",
    },
    {
        "id": "settings",
        "title": "Campaign settings",
        "caption": "Targeting, agent instructions and the hard daily limits the strategy agent cannot exceed.",
        "go": "settings",
    },
]


# ============================================================
# HELPERS
# ============================================================

def wait_settled(page: Page, ms: int = 1100) -> None:
    """Let data load and framer-motion finish before capturing."""

    try:
        page.wait_for_load_state("networkidle", timeout=6000)
    except PwTimeout:
        pass

    page.wait_for_timeout(ms)


def open_first_campaign(page: Page) -> str:
    """Click into the first campaign card and return its URL."""

    page.goto(f"{BASE}/dashboard")
    wait_settled(page)

    card = page.locator("button:has-text('Open campaign')").first

    if card.count() == 0:
        raise RuntimeError(
            "No campaign found on the dashboard. Create one first."
        )

    card.click()
    page.wait_for_url("**/dashboard/campaigns/**", timeout=15000)
    wait_settled(page)

    return page.url


def click_tab(page: Page, label: str) -> None:
    page.get_by_role("button", name=label, exact=True).first.click()
    wait_settled(page)


def expand_first_prospect(page: Page) -> None:
    row = page.locator("button").filter(has_text="No title").first

    # The prospect rows are the buttons inside the prospects panel; fall
    # back to the first chevron row if the filter above finds nothing.
    if row.count() == 0:
        row = page.locator("section button").nth(4)

    row.click()
    wait_settled(page, 900)


# ============================================================
# MAIN
# ============================================================

def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)

    for old in OUT.glob("*.png"):
        old.unlink()

    captured: list[dict] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(
            channel="chrome",
            headless=False,
            args=[f"--window-size={WIDTH},{HEIGHT + 120}"],
        )

        context = browser.new_context(
            viewport={"width": WIDTH, "height": HEIGHT},
            device_scale_factor=2,
            color_scheme="dark",
        )

        page = context.new_page()

        page.goto(f"{BASE}/auth")

        print()
        print("=" * 62)
        print("  A Chrome window has opened on the sign-in page.")
        print("  Sign in there. This script never sees your credentials.")
        print("  Recording starts automatically once the dashboard loads.")
        print("=" * 62)
        print()
        sys.stdout.flush()

        try:
            page.wait_for_url("**/dashboard**", timeout=SIGN_IN_TIMEOUT_MS)
        except PwTimeout:
            print("Timed out waiting for sign-in. Nothing captured.")
            browser.close()
            return 1

        print("Signed in. Recording...")
        sys.stdout.flush()

        wait_settled(page)

        campaign_url = open_first_campaign(page)

        for index, step in enumerate(STEPS):
            try:
                if step.get("go") == "dashboard":
                    page.goto(f"{BASE}/dashboard")
                    wait_settled(page)

                elif step.get("go") == "campaign":
                    page.goto(campaign_url)
                    wait_settled(page)

                elif step.get("go") == "settings":
                    page.goto(f"{campaign_url}/settings")
                    wait_settled(page)

                elif step.get("tab"):
                    click_tab(page, step["tab"])

                elif step.get("expand_first_prospect"):
                    expand_first_prospect(page)

                name = f"{index:02d}_{step['id']}.png"
                page.screenshot(path=str(OUT / name))

                captured.append(
                    {
                        "file": name,
                        "title": step["title"],
                        "caption": step["caption"],
                    }
                )

                print(f"  [{index + 1:2d}/{len(STEPS)}] {step['title']}")
                sys.stdout.flush()

            except Exception as exc:
                # One bad step must not lose the whole recording.
                print(f"  [skip] {step['id']}: {str(exc)[:110]}")
                sys.stdout.flush()

        (OUT / "steps.json").write_text(
            json.dumps(captured, indent=2),
            encoding="utf-8",
        )

        browser.close()

    print(f"\nCaptured {len(captured)} frames into {OUT}")
    print("Next: py -3.13 scripts/make_video.py")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
