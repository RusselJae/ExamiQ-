/* Dynamic label + year rows in the Add Section dialog (and standalone page).
 * "+ Add another section" clones the row template; ✕ removes a row
 * (minimum one row is kept and its remove button hidden).
 */
(function () {
    "use strict";

    function refreshRemoveButtons(container) {
        var rows = container.querySelectorAll("[data-section-row]");
        rows.forEach(function (row) {
            var btn = row.querySelector("[data-section-row-remove]");
            if (btn) btn.hidden = rows.length <= 1;
        });
    }

    document.addEventListener("click", function (event) {
        var addBtn = event.target.closest("[data-section-row-add]");
        if (addBtn) {
            var container = document.querySelector("[data-section-rows]");
            var template = document.getElementById("section-row-template");
            if (!container || !template) return;
            container.appendChild(template.content.cloneNode(true));
            refreshRemoveButtons(container);
            var inputs = container.querySelectorAll("[data-section-row]:last-child input");
            if (inputs.length) inputs[0].focus();
            return;
        }
        var removeBtn = event.target.closest("[data-section-row-remove]");
        if (removeBtn) {
            var row = removeBtn.closest("[data-section-row]");
            var wrap = removeBtn.closest("[data-section-rows]");
            if (row) row.remove();
            if (wrap) refreshRemoveButtons(wrap);
        }
    });

    document.querySelectorAll("[data-section-rows]").forEach(refreshRemoveButtons);
})();
