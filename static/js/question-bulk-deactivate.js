/** Select-all helper for the Saved Questions deactivation form. */
(function () {
    "use strict";
    var selectAll = document.querySelector("[data-select-all-bulk]");
    var boxes = Array.prototype.slice.call(
        document.querySelectorAll("[data-bulk-question]")
    );
    if (!selectAll || !boxes.length) return;

    selectAll.addEventListener("change", function () {
        boxes.forEach(function (box) {
            box.checked = selectAll.checked;
        });
    });
    boxes.forEach(function (box) {
        box.addEventListener("change", function () {
            selectAll.checked = boxes.every(function (item) { return item.checked; });
            selectAll.indeterminate = !selectAll.checked && boxes.some(function (item) {
                return item.checked;
            });
        });
    });
})();
