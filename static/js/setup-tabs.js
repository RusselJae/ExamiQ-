/* Start Review main tabs: Start Exam | Concepts to Review. */
(function () {
    "use strict";

    var tabs = document.querySelectorAll("[data-setup-tab]");
    if (!tabs.length) return;

    tabs.forEach(function (tab) {
        tab.addEventListener("click", function () {
            var target = tab.getAttribute("data-setup-tab");
            tabs.forEach(function (item) {
                var active = item === tab;
                item.classList.toggle("is-active", active);
                item.setAttribute("aria-selected", active ? "true" : "false");
            });
            document.querySelectorAll("[data-setup-panel]").forEach(function (panel) {
                panel.hidden = panel.getAttribute("data-setup-panel") !== target;
            });
        });
    });
})();
