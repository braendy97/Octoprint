(function () {
    "use strict";

    const root = document.querySelector("[data-leveling]");

    if (!root || root.dataset.mode !== "server-simulation") {
        return;
    }

    const role = name =>
        root.querySelector(`[data-role="${name}"]`);

    const action = name =>
        root.querySelector(`[data-action="${name}"]`);

    const all = selector =>
        Array.from(root.querySelectorAll(selector));

    const token = document.querySelector(
        'meta[name="lv-token"]'
    ).content;

    const profile = JSON.parse(
        document.getElementById("lv-profile").textContent
    );

    const names = ["A", "B", "C", "D", "M"];
    const xs = profile.mesh.x;
    const ys = profile.mesh.y;
    const mesh = [];

    for (let j = 0; j < ys.length; j++) {
        for (let k = 0; k < xs.length; k++) {
            const i = j % 2 ? xs.length - 1 - k : k;

            mesh.push({
                i, j,
                x: xs[i], y: ys[j],
                index: mesh.length
            });
        }
    }

    let state = null;
    let busy = false;
    let view = null;
    let notice = "Verbindung zur lokalen Simulation";

    const decimal = value =>
        Number(value).toFixed(2).replace(".", ",");

    function enable(name, allowed) {
        action(name).disabled = busy || !allowed;
    }

    function setBusy(value) {
        busy = value;
        root.dataset.busy = String(value);

        if (state) render();
    }

    async function request(path, body) {
        const headers = {
            "X-Leveling-Token": token
        };

        const options = {
            headers,
            cache: "no-store",
            credentials: "same-origin"
        };

        if (body !== undefined) {
            options.method = "POST";
            options.body = JSON.stringify(body);

            headers["Content-Type"] = "application/json";
        }

        const response = await fetch(path, options);
        const data = await response.json();

        return {
            ok: response.ok,
            data
        };
    }

    function validateState(value) {
        if (
            !value ||
            value.simulation !== true ||
            value.live_enabled !== false ||
            !Number.isInteger(value.revision)
        ) {
            throw new Error("Unbekannter Serverzustand");
        }

        return value;
    }

    function accept(value) {
        state = validateState(value);
    }

    function lockAll(message) {
        state = null;

        all("button, input, select").forEach(el => {
            el.disabled = true;
        });

        role("status").textContent =
            "Offline-Simulation: " + message;

        root.dataset.state = "UNAVAILABLE";
    }

    function renderBed(four) {
        const bed = role("bed");
        bed.replaceChildren();

        if (four) {
            bed.className = "lv-bed lv-four";

            const positions = {
                A: [3, 1],
                B: [3, 3],
                C: [1, 3],
                D: [1, 1],
                M: [2, 2]
            };

            names.forEach((name, index) => {
                const el = document.createElement("button");

                el.type = "button";
                el.textContent = name;
                el.dataset.corner = name;

                el.style.gridRow = positions[name][0];
                el.style.gridColumn = positions[name][1];

                el.disabled = busy || !state.ready ||
                    !state.temperature_stable ||
                    state.state !== "ADJUSTING";

                if (state.point === index) {
                    el.classList.add("lv-current");
                }

                bed.appendChild(el);
            });

            return;
        }

        bed.className = "lv-bed lv-mesh";
        bed.style.setProperty("--lv-columns", xs.length);
        bed.style.setProperty("--lv-rows", ys.length);

        const values = new Map();

        if (
            state.draft_values.length ||
            state.state === "ADJUSTING" && state.mode === "mesh"
        ) {
            state.draft_values.forEach(([i, j, value]) => {
                values.set(`${i},${j}`, value);
            });

        } else if (state.mesh_saved) {
            state.mesh_values.values.forEach((value, index) => {
                values.set(
                    `${index % xs.length},${Math.floor(index / xs.length)}`,
                    value
                );
            });
        }

        mesh.forEach(p => {
            const el = document.createElement("button");

            el.type = "button";
            el.disabled = true;
            el.style.gridRow = ys.length - p.j;
            el.style.gridColumn = p.i + 1;
            el.textContent = String(p.index + 1);

            const key = `${p.i},${p.j}`;

            if (values.has(key)) {
                el.classList.add("lv-measured");

                const value = document.createElement("small");
                value.textContent = decimal(values.get(key));

                el.appendChild(value);
            }

            if (
                state.mode === "mesh" &&
                state.state === "ADJUSTING" &&
                state.point === p.index
            ) {
                el.classList.add("lv-current");
            }

            bed.appendChild(el);
        });
    }

    function render() {
        if (!state) return;

        root.dataset.state = state.state;
        root.dataset.revision = String(state.revision);
        root.dataset.busy = String(busy);

        const ready = state.ready;
        const idle = ["IDLE", "FINISHED"].includes(state.state);
        const adjusting = state.state === "ADJUSTING";
        const measured = state.state === "MEASURED";
        const stable = state.temperature_stable;

        const four = adjusting && state.mode === "four";
        const measuring = adjusting && state.mode === "mesh";

        const meshView =
            measuring ||
            measured ||
            view === "mesh";

        role("mode-label").textContent =
            "PYTHON-SIMULATION / HARDWARE AUS";

        role("status").textContent =
            "Simulation: " + (state.error || notice) +
            " | " + state.state;

        enable("start-four", ready && idle && stable);
        enable("start-mesh", ready && idle && stable);

        ["previous", "next", "repeat", "finish-four"].forEach(name => {
            enable(name, ready && stable && four);
        });

        const z = state.position[2];

        enable(
            "z-up",
            ready && stable && measuring &&
            z + state.step_mm <= 2.00001
        );

        enable(
            "z-down",
            ready && stable && measuring &&
            z - state.step_mm >= -0.00001
        );

        enable("confirm", ready && stable && measuring);

        enable(
            "save",
            ready && measured && state.mesh_complete
        );

        enable(
            "activate",
            ready && idle &&
            state.mesh_trusted &&
            !state.mesh_stale &&
            !state.mesh_active &&
            state.mesh_values.values.some(value => value !== 0)
        );

        enable("deactivate", ready && idle && state.mesh_active);

        enable(
            "show",
            !adjusting && (state.mesh_saved || measured)
        );

        enable("abort", ready && (adjusting || measured));
        enable("heat", ready && idle);
        enable("pla", idle);
        enable("cool", ready);

        enable(
            "settle",
            ready && idle && !stable
        );

        enable(
            "recover",
            ready && state.state === "RECOVERY_REQUIRED"
        );

        enable(
            "reset",
            ready && state.state === "ERROR" &&
            !state.recovery_required
        );

        role("tool-target").disabled =
            busy || !ready || !idle;

        role("bed-target").disabled =
            busy || !ready || !idle;

        role("temperature-status").textContent =
            `Duese: ${state.actual_temperatures[0]} / ${state.target_temperatures[0]} C; ` +
            `Bett: ${state.actual_temperatures[1]} / ${state.target_temperatures[1]} C. ` +
            (stable ? "Temperatur bereit." : "Aufheizen simuliert.");

        role("workspace").hidden = !four && !meshView;
        role("four-controls").hidden = !four;
        role("mesh-controls").hidden = !measuring;
        role("progress-area").hidden = !meshView || four;

        role("workspace-title").textContent =
            four ? "Vierpunkt-Leveling" : "Mesh-Leveling";

        if (four || meshView) {
            renderBed(four);

            if (four) {
                role("current-point").textContent =
                    names[state.point];

            } else if (measuring) {
                role("current-point").textContent =
                    `${state.point + 1} / ${mesh.length}`;

            } else {
                role("current-point").textContent =
                    measured ?
                        "Vollstaendig gemessen" :
                        "Gespeichertes Mesh";
            }

            role("position").textContent =
                `X ${state.position[0]} / Y ${state.position[1]} mm`;

            role("z-position").textContent = decimal(z);
        }

        const count =
            measuring || measured ?
                state.mesh_completed :
                state.mesh_saved ? mesh.length : 0;

        role("progress").max = mesh.length;
        role("progress").value = count;

        role("progress-text").textContent =
            `${count} / ${mesh.length}`;

        let text = "Kein gespeichertes Mesh";

        if (state.mesh_saved) {
            text = state.mesh_active ?
                "Mesh aktiv (simuliert)" :
                "Mesh gespeichert, inaktiv";

            if (state.mesh_stale) {
                text += " - veraltet";

            } else if (!state.mesh_trusted) {
                text += " - nicht freigegeben";

            } else if (!state.mesh_values.values.some(v => v !== 0)) {
                text += " - Null-Mesh, nicht aktivierbar";
            }
        }

        if (measured) {
            text += " | Neuer Messentwurf vollstaendig";
        }

        if (state.recovery_required) {
            text += " | Wiederherstellung erforderlich";
        }

        role("mesh-status").textContent = text;

        all("[data-step]").forEach(el => {
            const selected =
                Number(el.dataset.step) === state.step_mm;

            el.disabled = busy || !ready || !measuring;

            el.classList.toggle(
                "lv-step-selected", selected
            );

            el.setAttribute(
                "aria-pressed", String(selected)
            );
        });
    }

    async function refresh() {
        if (busy) return;

        setBusy(true);

        try {
            const response = await request("/status");

            if (!response.ok) {
                throw new Error("Status nicht verfuegbar");
            }

            accept(response.data);

        } catch (error) {
            lockAll(error.message);

        } finally {
            setBusy(false);
        }
    }

    async function send(name, params = {}) {
        if (busy || !state) return;

        setBusy(true);

        try {
            const response = await request("/action", {
                action: name,
                revision: state.revision,
                session: state.session,
                params
            });

            if (response.data.state) {
                accept(response.data.state);
            }

            if (!response.ok) {
                notice = response.data.error || "Aktion abgelehnt";
                return;
            }

            if (name === "start_four") view = null;
            if (name === "start_mesh") view = "mesh";
            if (name === "save") view = "mesh";

            if ([
                "abort", "finish_four", "reset",
                "recover", "cool"
            ].includes(name)) {
                view = null;
            }

            notice = "Aktion bestaetigt: " + name;

        } catch (error) {
            // Never resend an uncertain action.
            lockAll(error.message);

        } finally {
            setBusy(false);
        }
    }

    root.addEventListener("click", event => {
        const el = event.target.closest("button");

        if (
            !el || el.disabled || busy ||
            !state || !root.contains(el)
        ) return;

        if (el.dataset.corner !== undefined) {
            send("corner", {
                name: el.dataset.corner
            });

            return;
        }

        if (el.dataset.step !== undefined) {
            send("step", {
                value: el.dataset.step
            });

            return;
        }

        switch (el.dataset.action) {
            case "start-four":
                send("start_four");
                break;

            case "start-mesh":
                send("start_mesh");
                break;

            case "finish-four":
                send("finish_four");
                break;

            case "z-up":
                send("adjust", {direction: 1});
                break;

            case "z-down":
                send("adjust", {direction: -1});
                break;

            case "heat":
                send("heat", {
                    tool: role("tool-target").valueAsNumber,
                    bed: role("bed-target").valueAsNumber
                });

                break;

            case "pla":
                role("tool-target").value =
                    profile.temperature_presets.PLA.tool0;

                role("bed-target").value =
                    profile.temperature_presets.PLA.bed;

                notice = "PLA-Sollwerte uebernommen";
                render();
                break;

            case "settle":
                send("settle_simulation");
                break;

            case "show":
                view = "mesh";
                render();
                break;

            case "previous":
            case "next":
            case "repeat":
            case "confirm":
            case "save":
            case "activate":
            case "deactivate":
            case "abort":
            case "cool":
            case "recover":
            case "reset":
                send(el.dataset.action);
                break;
        }
    });

    refresh();

    setInterval(() => {
        if (!busy) refresh();
    }, 1000);

})();
