import { spawn } from "node:child_process";
import {
    mkdtempSync, readFileSync, rmSync
} from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const [chrome, url] = process.argv.slice(2);

if (!chrome || !url) {
    throw new Error("Chrome path and URL required");
}

const temp = mkdtempSync(
    join(tmpdir(), "leveling-cdp-")
);

let child;
let ws;
let sequence = 0;
const pending = new Map();

const sleep = ms =>
    new Promise(resolve => setTimeout(resolve, ms));

async function until(fn, label, timeout = 20000) {
    const end = Date.now() + timeout;

    while (Date.now() < end) {
        try {
            const result = await fn();

            if (result) return result;

        } catch (_) {
        }

        await sleep(100);
    }

    throw new Error("Timeout: " + label);
}

function cdp(method, params = {}) {
    const id = ++sequence;

    return new Promise((resolve, reject) => {
        const timer = setTimeout(() => {
            pending.delete(id);
            reject(new Error("CDP timeout: " + method));
        }, 60000);

        pending.set(id, {
            resolve(value) {
                clearTimeout(timer);
                resolve(value);
            },

            reject(error) {
                clearTimeout(timer);
                reject(error);
            }
        });

        ws.send(JSON.stringify({
            id, method, params
        }));
    });
}

try {
    child = spawn(chrome, [
        "--headless",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-background-networking",
        "--disable-sync",
        "--disable-extensions",
        "--disable-gpu",
        "--remote-debugging-port=0",
        "--remote-debugging-address=127.0.0.1",
        "--window-size=1280,900",
        "--user-data-dir=" + temp,
        url
    ], {
        stdio: "ignore",
        windowsHide: true
    });

    const port = await until(() => {
        return readFileSync(
            join(temp, "DevToolsActivePort"),
            "utf8"
        ).split(/\r?\n/)[0];

    }, "DevToolsActivePort");

    const page = await until(async () => {
        const response = await fetch(
            `http://127.0.0.1:${port}/json/list`
        );

        const tabs = await response.json();

        return tabs.find(tab =>
            tab.type === "page" &&
            tab.url.startsWith(url)
        );

    }, "simulation page");

    ws = new WebSocket(
        page.webSocketDebuggerUrl
    );

    await new Promise((resolve, reject) => {
        ws.addEventListener("open", resolve, {once: true});
        ws.addEventListener("error", reject, {once: true});
    });

    ws.addEventListener("message", event => {
        const value = JSON.parse(event.data);

        if (!pending.has(value.id)) return;

        const entry = pending.get(value.id);
        pending.delete(value.id);

        if (value.error) {
            entry.reject(
                new Error(JSON.stringify(value.error))
            );

        } else {
            entry.resolve(value.result);
        }
    });


    // LV01-F1-R3: wait for actual document and controller.
    // The target may be listed by Chrome before its DOM is ready.

    let lastDocumentProbe = null;

    try {
        await until(async () => {
            const response = await cdp("Runtime.evaluate", {
                returnByValue: true,
                expression: String.raw`
                    (() => {
                        const root = document.querySelector("[data-leveling]");

                        return {
                            url: location.href,
                            title: document.title,
                            ready: document.readyState,
                            rootFound: Boolean(root),
                            mode: root ? root.dataset.mode : null,
                            state: root ? root.dataset.state : null,
                            busy: root ? root.dataset.busy : null
                        };
                    })()
                `
            });

            if (response.exceptionDetails) {
                return false;
            }

            lastDocumentProbe = response.result.value;

            const p = lastDocumentProbe;

            return Boolean(
                p &&
                p.url === url + "/" &&
                p.ready === "complete" &&
                p.rootFound &&
                p.mode === "server-simulation" &&
                p.state === "IDLE" &&
                p.busy === "false"
            );

        }, "Leveling DOM and controller readiness", 30000);

    } catch (error) {
        console.log(
            "BROWSER_DOCUMENT_PROBE=" +
            JSON.stringify(lastDocumentProbe)
        );

        throw error;
    }

    console.log(
        "BROWSER_DOCUMENT_PROBE=" +
        JSON.stringify(lastDocumentProbe)
    );

    console.log("BROWSER_DOM_READY=PASS");
    console.log("BROWSER_CONTROLLER_READY=PASS");


    const result = await cdp("Runtime.evaluate", {
        awaitPromise: true,
        returnByValue: true,
        expression: String.raw`
(async function () {
    const results = [];

    const sleep = ms =>
        new Promise(resolve => setTimeout(resolve, ms));

    async function wait(fn) {
        const end = Date.now() + 10000;

        while (Date.now() < end) {
            if (fn()) return;
            await sleep(20);
        }

        throw new Error("Browser state timeout");
    }

    function check(name, condition) {
        results.push({
            name,
            passed: Boolean(condition)
        });

        if (!condition) throw new Error(name);
    }

    const root = document.querySelector("[data-leveling]");

    const role = name =>
        root.querySelector('[data-role="' + name + '"]');

    const action = name =>
        root.querySelector('[data-action="' + name + '"]');

    const revision = () =>
        Number(root.dataset.revision);

    async function command(el) {
        await wait(() => root.dataset.busy === "false");

        if (!el || el.disabled) {
            throw new Error(
                "Unavailable action: " +
                (el && el.dataset.action)
            );
        }

        const previous = revision();

        el.click();

        await wait(() =>
            root.dataset.busy === "false" &&
            revision() > previous
        );
    }

    const click = name => command(action(name));

    function state() {
        return root.dataset.state;
    }

    try {
        await wait(() =>
            root.dataset.state === "IDLE" &&
            root.dataset.busy === "false"
        );

        check("SERVER_READY", !action("start-four").disabled);

        await click("start-four");

        check(
            "FOUR_START",
            role("current-point").textContent === "A"
        );

        await click("next");

        check(
            "FOUR_NEXT",
            role("current-point").textContent === "B"
        );

        await click("finish-four");

        check("FOUR_FINISHED", state() === "FINISHED");

        await click("start-mesh");

        check(
            "MESH_START",
            role("current-point").textContent === "1 / 25"
        );

        const up = action("z-up").getBoundingClientRect();
        const down = action("z-down").getBoundingClientRect();

        const steps = Array.from(
            root.querySelectorAll("[data-step]")
        ).map(el => el.getBoundingClientRect());

        check(
            "VERTICAL_Z_LAYOUT",
            steps.length === 3 &&
            steps.every(r =>
                r.top >= up.bottom - 1 &&
                r.bottom <= down.top + 1
            )
        );

        await command(
            root.querySelector('[data-step="0.01"]')
        );

        await click("z-up");

        check(
            "Z_UP",
            role("z-position").textContent === "0,21"
        );

        await click("confirm");

        check(
            "FIRST_MEASUREMENT",
            role("progress").value === 1
        );

        check(
            "DRAFT_VALUE_VISIBLE",
            role("bed").querySelector("small").textContent === "0,21"
        );

        check(
            "STEP_RETAINED",
            root.querySelector('[data-step="0.01"]')
                .getAttribute("aria-pressed") === "true"
        );

        for (let i = 1; i < 25; i++) {
            await click("confirm");
        }

        check("MESH_MEASURED", state() === "MEASURED");

        check(
            "MESH_COMPLETE",
            role("progress").value === 25
        );

        check(
            "NO_PARALLEL_SESSION",
            action("start-four").disabled
        );

        await click("save");

        check(
            "MESH_SAVED",
            state() === "FINISHED" &&
            !action("activate").disabled
        );

        await click("activate");

        check(
            "MESH_ACTIVE",
            !action("deactivate").disabled
        );

        await click("deactivate");

        check(
            "MESH_INACTIVE",
            !action("activate").disabled
        );

        await click("start-four");
        await click("finish-four");

        check(
            "STALE_MESH_BLOCKED",
            action("activate").disabled
        );

        await click("heat");

        check(
            "HEATING_BLOCKS_START",
            action("start-mesh").disabled
        );

        await click("settle");

        check(
            "TEMPERATURE_READY",
            !action("start-mesh").disabled
        );

        await click("cool");

        check(
            "TEMPERATURE_OFF",
            role("temperature-status").textContent.includes("/ 0")
        );

        return {
            results,
            error: null
        };

    } catch (error) {
        return {
            results,
            error: String(error)
        };
    }
})()
`
    });

    if (result.exceptionDetails) {
        throw new Error(
            JSON.stringify(result.exceptionDetails)
        );
    }

    const data = result.result.value;

    let passed = 0;

    for (const test of data.results) {
        console.log(
            "INTEGRATED_BROWSER_" + test.name + "=" +
            (test.passed ? "PASS" : "FAIL")
        );

        passed += Number(test.passed);
    }

    console.log("INTEGRATED_BROWSER_TESTS_PASSED=" + passed);

    if (data.error) {
        throw new Error(data.error);
    }

    if (passed !== data.results.length || passed < 15) {
        throw new Error("Incomplete integrated browser tests");
    }

    console.log("INTEGRATED_BROWSER_TESTS=PASS");

} finally {
    if (ws) {
        try {
            if (ws.readyState === WebSocket.OPEN) {
                ws.send(JSON.stringify({
                    id: ++sequence,
                    method: "Browser.close"
                }));

                await sleep(300);
                ws.close();
            }
        } catch (_) {
        }
    }

    if (child) {
        try {
            child.kill();
        } catch (_) {
        }
    }

    try {
        rmSync(temp, {
            recursive: true,
            force: true,
            maxRetries: 5,
            retryDelay: 200
        });
    } catch (_) {
        console.log("TEMP_BROWSER_PROFILE_CLEANUP=PENDING");
    }
}
