"""Offline DOM integration tests in a temporary Chrome profile."""

import argparse
import html
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from plugin.leveling.preview import build_preview


TEST_SCRIPT = r"""
<script>
(function () {
    "use strict";

    const results = [];
    let error = null;

    const root = document.querySelector("[data-leveling]");
    const role = name => root.querySelector(`[data-role="${name}"]`);
    const action = name => root.querySelector(`[data-action="${name}"]`);

    function check(name, condition) {
        results.push({name, passed: Boolean(condition)});
        if (!condition) throw new Error(name);
    }

    function click(name) {
        const el = action(name);
        if (!el || el.disabled) {
            throw new Error("Action unavailable: " + name);
        }
        el.click();
    }

    function step(value) {
        const el = root.querySelector(`[data-step="${value}"]`);
        if (!el || el.disabled) {
            throw new Error("Step unavailable: " + value);
        }
        el.click();
    }

    function corner(index) {
        root.querySelector(`[data-corner="${index}"]`).click();
    }

    function point() {
        return role("current-point").textContent;
    }

    function z() {
        return role("z-position").textContent;
    }

    function progress() {
        return role("progress").value;
    }

    function finishMesh() {
        let remaining = 25 - progress();

        for (let i = 0; i < remaining; i++) {
            click("confirm");
        }
    }

    function meshValues() {
        return Array.from(
            role("bed").querySelectorAll("small")
        ).map(el => el.textContent);
    }

    try {
        check("SIMULATION_READY", !action("start-four").disabled);
        check("EMPTY_MESH_SAVE_BLOCKED", action("save").disabled);
        check("EMPTY_MESH_ACTIVATE_BLOCKED", action("activate").disabled);

        click("pla");
        check("PLA_NOZZLE", role("tool-target").value === "190");
        check("PLA_BED", role("bed-target").value === "60");

        click("heat");
        check("HEAT_SIMULATED",
              role("temperature-status").textContent.includes("190"));

        click("cool");
        check("HEAT_OFF",
              role("temperature-status").textContent.includes("aus"));

        click("start-four");
        check("FOUR_START_A", point() === "A");
        check("PARALLEL_START_BLOCKED", action("start-mesh").disabled);

        click("next");
        check("FOUR_NEXT_B", point() === "B");

        click("previous");
        check("FOUR_PREVIOUS_A", point() === "A");

        corner(3);
        check("FOUR_DIRECT_D", point() === "D");

        corner(4);
        check("FOUR_CENTER", point() === "M");

        click("repeat");
        check("FOUR_REPEAT", point() === "M");

        click("next");
        check("FOUR_WRAP_A", point() === "A");

        click("finish-four");
        check("FOUR_FINISHED", role("workspace").hidden);
        check("NO_MESH_ACTIVATION_ON_EXIT", action("activate").disabled);

        click("start-mesh");
        check("MESH_25_POINTS",
              role("bed").querySelectorAll("button").length === 25);
        check("MESH_FIRST_POINT", point() === "1 / 25");
        check("MESH_START_Z", z() === "0,20");

        const upRect = action("z-up").getBoundingClientRect();
        const downRect = action("z-down").getBoundingClientRect();
        const confirmRect = action("confirm").getBoundingClientRect();

        const stepRects = Array.from(
            root.querySelectorAll("[data-step]")
        ).map(el => el.getBoundingClientRect());

        check("Z_LAYOUT_UP_ABOVE_DOWN",
              upRect.height > 0 &&
              downRect.height > 0 &&
              upRect.bottom <= downRect.top + 1);

        check("Z_LAYOUT_STEPS_BETWEEN_ARROWS",
              stepRects.length === 3 &&
              stepRects.every((r, i) =>
                  r.width > 0 &&
                  r.height > 0 &&
                  r.top >= upRect.bottom - 1 &&
                  r.bottom <= downRect.top + 1 &&
                  Math.abs(r.top - stepRects[0].top) < 1 &&
                  (i === 0 || r.left >= stepRects[i - 1].right - 1)
              ));

        check("Z_LAYOUT_EQUAL_ARROW_WIDTHS",
              upRect.width > 0 &&
              Math.abs(upRect.width - downRect.width) < 1 &&
              Math.abs(upRect.left - downRect.left) < 1);

        check("Z_LAYOUT_CONFIRM_BELOW_DOWN",
              confirmRect.height > 0 &&
              confirmRect.top >= downRect.bottom + 8);


        check("PARTIAL_SAVE_BLOCKED", action("save").disabled);

        const sixth = Array.from(
            role("bed").querySelectorAll("button")
        ).find(el => el.textContent === "6");

        check("MESH_ZIGZAG",
              sixth.style.gridColumnStart === "5" &&
              sixth.style.gridRowStart === "4");

        step("0.01");
        click("z-up");
        check("Z_UP_001", z() === "0,21");
        click("z-down");
        check("Z_DOWN_001", z() === "0,20");

        step("0.02");
        click("z-up");
        check("Z_UP_002", z() === "0,22");

        click("confirm");
        check("MESH_PROGRESS_1", progress() === 1);
        check("MESH_SECOND_POINT", point() === "2 / 25");
        check("MESH_NEW_POINT_Z", z() === "0,20");

        check("Z_STEP_RETAINED",
              root.querySelector('[data-step="0.02"]')
                  .getAttribute("aria-pressed") === "true");

        finishMesh();
        check("MESH_PROGRESS_25", progress() === 25);
        check("MESH_SAVE_AVAILABLE", !action("save").disabled);
        check("MESH_NOT_AUTO_ACTIVATED", action("activate").disabled);
        check("MESH_VALUES_COMPLETE", meshValues().length === 25);
        check("MESH_FIRST_VALUE", meshValues()[0] === "0,22");

        click("save");
        check("SAVED_PROGRESS", progress() === 25);
        check("SAVED_ACTIVATE_AVAILABLE", !action("activate").disabled);

        click("activate");
        check("MESH_ACTIVE", !action("deactivate").disabled);

        click("deactivate");
        check("MESH_INACTIVE", !action("activate").disabled);

        click("start-mesh");
        step("0.10");
        click("z-up");
        check("Z_UP_010", z() === "0,30");

        click("confirm");
        finishMesh();

        check("NEW_DRAFT_DISPLAYED", meshValues()[0] === "0,30");
        check("OLD_MESH_ACTIVATION_BLOCKED", action("activate").disabled);

        click("show");
        check("NEW_DRAFT_SHOW", meshValues()[0] === "0,30");

        click("save");
        check("NEW_SAVED_MESH", meshValues()[0] === "0,30");

        click("activate");
        click("start-four");
        click("finish-four");

        check("STALE_MESH_BLOCKED", action("activate").disabled);
        check("STALE_MESH_REPORTED",
              role("mesh-status").textContent.includes("veraltet"));

        click("start-mesh");
        click("confirm");
        click("abort");

        check("ABORT_FINISHED", role("workspace").hidden);
        check("ABORT_DRAFT_NOT_SAVABLE", action("save").disabled);

        click("show");
        check("ABORT_PRESERVES_OLD_MESH", meshValues()[0] === "0,30");

        click("start-mesh");
        step("0.10");

        for (let i = 0; i < 25; i++) {
            click("z-down");
            click("z-down");

            if (i === 0) {
                check("Z_DOWN_010", z() === "0,00");
                check("NEGATIVE_Z_BLOCKED", action("z-down").disabled);
            }

            click("confirm");
        }

        check("ZERO_MESH_COMPLETE", progress() === 25);
        click("save");
        check("ZERO_MESH_ACTIVATION_BLOCKED", action("activate").disabled);

    } catch (exc) {
        error = String(exc);
    }

    const out = document.createElement("pre");
    out.id = "lv-test-result";
    out.textContent = JSON.stringify({results, error});
    document.body.appendChild(out);
})();
</script>
"""


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--chrome", required=True, type=Path)
    args = parser.parse_args()

    source = build_preview()

    if source.count("</body>") != 1:
        raise RuntimeError("Unexpected preview structure")

    source = source.replace(
        "</body>", TEST_SCRIPT + "\n</body>"
    )

    env = os.environ.copy()

    for name in (
        "GH_TOKEN", "GITHUB_TOKEN",
        "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN"
    ):
        env.pop(name, None)

    with tempfile.TemporaryDirectory(
        prefix="leveling-browser-",
        ignore_cleanup_errors=True
    ) as folder:
        root = Path(folder)
        page = root / "test.html"
        page.write_text(source, encoding="utf-8")

        command = [
            str(args.chrome),
            "--headless",
            "--dump-dom",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-networking",
            "--disable-sync",
            "--disable-extensions",
            "--disable-gpu",
            "--window-size=1280,900",
            "--user-data-dir=" + str(root / "profile"),
            page.as_uri(),
        ]

        result = subprocess.run(
            command,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=90
        )

        print("CHROME_EXITCODE=" + str(result.returncode))

        if result.returncode:
            print(result.stderr[-2000:])
            raise RuntimeError("Chrome execution failed")

        match = re.search(
            r'<pre id="lv-test-result">([^<]*)</pre>',
            result.stdout
        )

        if not match:
            print(result.stderr[-2000:])
            raise RuntimeError("Browser test result missing")

        data = json.loads(html.unescape(match.group(1)))

        passed = 0

        for test in data["results"]:
            outcome = "PASS" if test["passed"] else "FAIL"
            print(f'BROWSER_TEST_{test["name"]}={outcome}')
            passed += int(test["passed"])

        print("BROWSER_TESTS_PASSED=" + str(passed))

        if data["error"]:
            print("BROWSER_TEST_ERROR=" + data["error"])
            raise SystemExit(1)

        if passed != 56:
            raise RuntimeError(
                f"Unexpected browser test count: {passed}"
            )

        print("BROWSER_FUNCTION_TESTS=PASS")


if __name__ == "__main__":
    main()
