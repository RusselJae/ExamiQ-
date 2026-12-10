/* Section create/bulk/edit dialogs on the Program Sections list.
 *
 * Buttons with data-section-dialog-open="<dialog-id>" open the matching
 * native <dialog>; forms post to the standalone create/bulk/edit endpoints.
 * No-JS fallback: the standalone form pages still exist at the same URLs.
 */
(function () {
    "use strict";

    function openDialog(dialog) {
        if (dialog && typeof dialog.showModal === "function") {
            dialog.showModal();
        }
    }

    function closeDialog(dialog) {
        if (dialog && typeof dialog.close === "function") {
            dialog.close();
        }
    }

    document.addEventListener("click", function (event) {
        var opener = event.target.closest("[data-section-dialog-open]");
        if (opener) {
            openDialog(document.getElementById(opener.getAttribute("data-section-dialog-open")));
            return;
        }
        var closer = event.target.closest("[data-section-dialog-close]");
        if (closer) {
            closeDialog(closer.closest("dialog"));
            return;
        }
        var dialogEl = event.target.closest("dialog.coord-dialog");
        if (dialogEl && event.target === dialogEl) {
            closeDialog(dialogEl);
        }
    });
})();
