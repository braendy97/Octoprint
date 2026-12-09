(function () {
    "use strict";

    function initialize(root) {
        const role = name => root.querySelector(`[data-role="${name}"]`);
        const button = name => root.querySelector(`[data-action="${name}"]`);
        const all = selector => Array.from(root.querySelectorAll(selector));

        // This module has no transport and never sends printer commands.
        // The default template remains locked outside the offline preview.
        if (root.dataset.mode !== "simulation") {
            all("button, input, select").forEach(el => {
                el.disabled = true;
            });
            return;
        }

        const source = document.getElementById("lv-preview-profile");
        if (!source) return;

        let profile;
        try {
            profile = JSON.parse(source.textContent);
        } catch (_) {
            return;
        }

        const corners = profile.four_point;
        const names = ["A", "B", "C", "D", "M"];
        const xs = profile.mesh.x;
        const ys = profile.mesh.y;

        const mesh = [];
        for (let j = 0; j < ys.length; j++) {
            for (let k = 0; k < xs.length; k++) {
                const i = j % 2 ? xs.length - 1 - k : k;
                mesh.push({
                    i, j, x: xs[i], y: ys[j],
                    index: mesh.length
                });
            }
        }

        const state = {
            mode: null,
            running: false,
            point: 0,
            z: 20,
            step: 2,
            draft: [],
            saved: null,
            active: false,
            stale: false
        };

        const decimal = value =>
            Number(value).toFixed(2).replace(".", ",");

        const status = text => {
            role("status").textContent = "Simulation: " + text;
        };

        const enable = (name, enabled) => {
            button(name).disabled = !enabled;
        };

        function renderBed() {
            const bed = role("bed");
            bed.replaceChildren();

            if (state.mode === "four") {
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
                    el.dataset.corner = String(index);
                    el.style.gridRow = positions[name][0];
                    el.style.gridColumn = positions[name][1];
                    el.disabled = !state.running;

                    if (index === state.point) {
                        el.classList.add("lv-current");
                    }
                    bed.appendChild(el);
                });

                return;
            }

            bed.className = "lv-bed lv-mesh";
            bed.style.setProperty("--lv-columns", xs.length);
            bed.style.setProperty("--lv-rows", ys.length);

            const values = (state.running || state.draft.length > 0) ? state.draft :
                (state.saved || state.draft);

            mesh.forEach(p => {
                const el = document.createElement("button");
                el.type = "button";
                el.disabled = true;
                el.style.gridRow = ys.length - p.j;
                el.style.gridColumn = p.i + 1;
                el.textContent = String(p.index + 1);

                if (values[p.index] !== undefined) {
                    el.classList.add("lv-measured");
                    const value = document.createElement("small");
                    value.textContent = decimal(values[p.index] / 100);
                    el.appendChild(value);
                }

                if (state.running && p.index === state.point) {
                    el.classList.add("lv-current");
                }

                bed.appendChild(el);
            });
        }

        function render() {
            const four = state.mode === "four";
            const measuring = state.mode === "mesh" && state.running;
            const complete = state.draft.length === mesh.length;

            role("workspace").hidden = state.mode === null;
            role("four-controls").hidden = !four || !state.running;
            role("mesh-controls").hidden = !measuring;
            role("progress-area").hidden = state.mode !== "mesh";

            role("workspace-title").textContent =
                four ? "Vierpunkt-Leveling" : "Mesh-Leveling";

            enable("start-four", !state.running);
            enable("start-mesh", !state.running);

            ["previous", "next", "repeat", "finish-four"].forEach(name => {
                enable(name, four && state.running);
            });

            ["z-up", "z-down", "confirm"].forEach(name => {
                enable(name, measuring);
            });

            enable("z-down", measuring && state.z >= state.step);

            enable("abort", state.running);
            enable("save", complete && !state.running);

            const valid = state.saved &&
                state.saved.length === mesh.length &&
                state.saved.some(value => value !== 0);

            enable("activate", valid && !complete && !state.active &&
                !state.stale && !state.running);
            enable("deactivate", state.active && !state.running);
            enable("show", !state.running &&
                Boolean(state.saved || complete));

            let meshStatus = "Kein gespeichertes Mesh";

            if (state.saved) {
                meshStatus = state.active ?
                    "Mesh aktiv (simuliert)" :
                    "Mesh gespeichert, inaktiv (simuliert)";

                if (state.stale) {
                    meshStatus += " – nach mechanischer Einstellung veraltet";
                } else if (!valid) {
                    meshStatus += " – Null-Mesh, nicht aktivierbar";
                }
            }

            if (complete) {
                meshStatus += " | Neuer Messentwurf vollständig";
            }

            role("mesh-status").textContent = meshStatus;

            if (state.mode !== null) {
                renderBed();

                if (four) {
                    const name = names[state.point];
                    const xy = corners[name];

                    role("current-point").textContent = name;
                    role("position").textContent =
                        `X ${xy[0]} / Y ${xy[1]} mm`;
                } else if (measuring) {
                    const p = mesh[state.point];

                    role("current-point").textContent =
                        `${state.point + 1} / ${mesh.length}`;
                    role("position").textContent =
                        `X ${p.x} / Y ${p.y} mm`;
                } else {
                    role("current-point").textContent = complete ?
                        "Vollständig" : "Gespeichertes Mesh";
                    role("position").textContent = "";
                }
            }

            role("z-position").textContent = decimal(state.z / 100);

            const count = (state.running || state.draft.length > 0) ?
                state.draft.length :
                (state.saved || state.draft).length;

            role("progress").max = mesh.length;
            role("progress").value = count;
            role("progress-text").textContent = `${count} / ${mesh.length}`;

            all("[data-step]").forEach(el => {
                const selected =
                    Math.round(Number(el.dataset.step) * 100) === state.step;

                el.disabled = !measuring;
                el.classList.toggle("lv-step-selected", selected);
                el.setAttribute("aria-pressed", String(selected));
            });
        }

        function start(mode) {
            if (state.running) return;

            state.mode = mode;
            state.running = true;
            state.point = 0;
            state.active = false;
            state.draft = [];
            state.z = Math.round(
                profile.firmware_reference_heights_mm.mesh_start * 100
            );

            if (mode === "four" && state.saved) {
                state.stale = true;
            }

            status(mode === "four" ?
                "Punkt A ausgewählt." :
                "Messpunkt 1 bereit.");

            render();
        }

        function setPreset() {
            const pla = profile.temperature_presets.PLA;
            role("tool-target").value = pla.tool0;
            role("bed-target").value = pla.bed;
            status("PLA-Sollwerte übernommen.");
        }

        root.addEventListener("click", event => {
            const el = event.target.closest("button");
            if (!el || el.disabled || !root.contains(el)) return;

            if (el.dataset.corner !== undefined &&
                state.mode === "four" && state.running) {
                state.point = Number(el.dataset.corner);
                status("Punkt " + names[state.point] + " ausgewählt.");
                render();
                return;
            }

            if (el.dataset.step !== undefined &&
                state.mode === "mesh" && state.running) {
                const requested = Math.round(Number(el.dataset.step) * 100);

                if ([1, 2, 10].includes(requested)) {
                    state.step = requested;
                    render();
                }
                return;
            }

            switch (el.dataset.action) {
                case "start-four":
                    start("four");
                    return;

                case "start-mesh":
                    start("mesh");
                    return;

                case "pla":
                    setPreset();
                    break;

                case "heat": {
                    const t = role("tool-target").valueAsNumber;
                    const b = role("bed-target").valueAsNumber;

                    if (!Number.isInteger(t) || !Number.isInteger(b) ||
                        t < 0 || t > 250 || b < 0 || b > 100) {
                        status("Ungültige Sollwerte im UI-Entwurf.");
                        break;
                    }

                    role("temperature-status").textContent =
                        `Simulierte Sollwerte: Düse ${t} °C / Bett ${b} °C`;
                    status("Temperaturanforderung simuliert.");
                    break;
                }

                case "cool":
                    role("temperature-status").textContent =
                        "Heizung aus (simuliert)";
                    break;

                case "next":
                    if (state.mode === "four" && state.running) {
                        state.point = state.point >= 3 ? 0 : state.point + 1;
                        status("Nächster Einstellpunkt ausgewählt.");
                    }
                    break;

                case "previous":
                    if (state.mode === "four" && state.running) {
                        state.point = state.point === 4 ? 3 :
                            (state.point + 3) % 4;
                        status("Vorheriger Einstellpunkt ausgewählt.");
                    }
                    break;

                case "repeat":
                    status("Erneutes Anfahren nur simuliert.");
                    break;

                case "finish-four":
                    state.running = false;
                    state.mode = null;
                    status("Vierpunkt-Leveling beendet. Mesh bleibt aus.");
                    break;

                case "z-up":
                    if (state.mode === "mesh" && state.running) {
                        state.z += state.step;
                    }
                    break;

                case "z-down":
                    if (state.mode === "mesh" && state.running &&
                        state.z >= state.step) {
                        state.z -= state.step;
                    }
                    break;

                case "confirm":
                    if (state.mode !== "mesh" || !state.running) break;

                    state.draft.push(state.z);

                    if (state.draft.length === mesh.length) {
                        state.running = false;
                        status("Alle Messpunkte bestätigt. Speichern möglich.");
                    } else {
                        state.point++;
                        state.z = Math.round(
                            profile.firmware_reference_heights_mm.mesh_start * 100
                        );
                        status(`Messpunkt ${state.point + 1} bereit.`);
                    }
                    break;

                case "save":
                    if (state.running ||
                        state.draft.length !== mesh.length) break;

                    state.saved = state.draft.slice();
                    state.draft = [];
                    state.stale = false;
                    state.active = false;
                    status("Mesh im Browser-Speicher simuliert. Kein EEPROM.");
                    break;

                case "activate":
                    if (state.saved && state.draft.length === 0 && !state.stale && !state.running &&
                        state.saved.some(value => value !== 0)) {
                        state.active = true;
                        status("Mesh-Aktivierung simuliert.");
                    }
                    break;

                case "deactivate":
                    state.active = false;
                    status("Mesh-Deaktivierung simuliert.");
                    break;

                case "show":
                    state.mode = "mesh";
                    state.running = false;
                    status("Höhenkarte anzeigen.");
                    break;

                case "abort":
                    state.running = false;
                    state.mode = null;
                    state.draft = [];
                    state.active = false;
                    status("Messung abgebrochen. Keine Hardwareaktion.");
                    break;
            }

            render();
        });

        role("mode-label").textContent = "OFFLINE-SIMULATION";
        role("tool-target").disabled = false;
        role("bed-target").disabled = false;

        ["pla", "heat", "cool"].forEach(name => enable(name, true));

        setPreset();
        status("Bereit. Keine Verbindung zum Drucker.");
        render();
    }

    document.querySelectorAll("[data-leveling]").forEach(initialize);
})();
