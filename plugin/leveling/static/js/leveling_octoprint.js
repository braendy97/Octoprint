$(function () {
    "use strict";

    function LevelingViewModel(parameters) {
        const self = this;

        self.loginState = parameters[0];
        self.access = parameters[1];

        let root = null;
        let busy = false;

        function role(name) {
            return root.querySelector(`[data-role="${name}"]`);
        }

        function lockAll(message) {
            if (!root) return;

            root.querySelectorAll("button,input,select")
                .forEach(el => { el.disabled = true; });

            root.dataset.state = "LOCKED";

            role("mode-label").textContent =
                "HARDWARE GESPERRT";

            role("status").textContent = message;
        }

        function refresh() {
            if (!root || busy) return;

            lockAll("Leveling: Hardwarefreigabe ausstehend");

            if (!self.loginState.hasPermission(
                self.access.permissions.STATUS
            )) {
                role("status").textContent =
                    "Keine Statusberechtigung";
                return;
            }

            busy = true;

            const url =
                OctoPrint.getBlueprintUrl("leveling") +
                "status";

            OctoPrint.get(url)
                .done(function (data) {
                    if (
                        !data ||
                        data.live_enabled !== false ||
                        data.mode !== "hardware-locked"
                    ) {
                        lockAll("Unbekannter Pluginzustand");
                        return;
                    }

                    lockAll(
                        data.operational
                            ? "Drucker verbunden. Leveling gesperrt."
                            : "Drucker nicht bereit. Leveling gesperrt."
                    );

                    const temps = data.temperatures || {};

                    const format = item => {
                        if (!item || item.actual === null) {
                            return "--";
                        }

                        return String(item.actual) + " / " +
                            (item.target === null
                                ? "--" : String(item.target)) +
                            " C";
                    };

                    role("temperature-status").textContent =
                        "Duese: " + format(temps.tool0) +
                        " | Bett: " + format(temps.bed);
                })
                .fail(function () {
                    lockAll("Pluginstatus nicht verfuegbar");
                })
                .always(function () {
                    busy = false;
                });
        }

        self.onStartupComplete = function () {
            root = document.querySelector(
                "#tab_plugin_leveling [data-leveling]"
            );

            if (!root) return;

            lockAll("Leveling: Hardwarefreigabe ausstehend");

            refresh();
        };

        self.onTabChange = function (current) {
            if (current === "#tab_plugin_leveling") {
                refresh();
            }
        };

        self.onUserLoggedIn = refresh;

        self.onUserLoggedOut = function () {
            lockAll("Anmeldung erforderlich");

            if (root) {
                role("temperature-status").textContent = "";
            }
        };

        self.onDataUpdaterReconnect = refresh;

        self.onDataUpdaterDisconnect = function () {
            lockAll("OctoPrint-Verbindung unterbrochen");
            return true;
        };
    }

    OCTOPRINT_VIEWMODELS.push({
        construct: LevelingViewModel,
        dependencies: [
            "loginStateViewModel",
            "accessViewModel"
        ],
        elements: ["#tab_plugin_leveling"]
    });
});
