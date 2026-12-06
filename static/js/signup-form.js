/**
 * Student signup: one registration flow driven by automatic COR analysis.
 * Student type, identity, year, section, and courses all come from the COR.
 */
(function () {
    "use strict";

    function readJson(id) {
        var el = document.getElementById(id);
        if (!el) return null;
        try {
            return JSON.parse(el.textContent);
        } catch (e) {
            return null;
        }
    }

    function escHtml(text) {
        return String(text == null ? "" : text).replace(/[&<>"']/g, function (c) {
            return {
                "&": "&amp;",
                "<": "&lt;",
                ">": "&gt;",
                '"': "&quot;",
                "'": "&#39;",
            }[c];
        });
    }

    var signupForm = document.getElementById("signup-form");
    var analyzeUrl = signupForm ? signupForm.getAttribute("data-cor-analyze-url") : "";
    var corZone = document.getElementById("cor-upload-zone");
    var corEmpty = document.getElementById("cor-upload-empty");
    var corFileState = document.getElementById("cor-upload-file");
    var corFileInput = document.getElementById("id_cor_upload");
    var corFileName = document.getElementById("cor-file-name");
    var corFileStatus = document.getElementById("cor-file-status");
    var corFileExt = document.getElementById("cor-file-ext");
    var corFileClear = document.getElementById("cor-file-clear");
    var corSwitchFile = document.getElementById("cor-switch-file");
    var corResult = document.getElementById("cor-analyze-result");
    var detectedList = document.getElementById("detected-courses-list");
    var facultyPicker = document.getElementById("faculty-picker-wrapper");
    var analyzed = false;
    var analyzing = false;

    function setValue(id, value) {
        var input = document.getElementById(id);
        if (input) input.value = value == null ? "" : String(value);
    }

    function formatSize(bytes) {
        if (!bytes && bytes !== 0) return "";
        if (bytes < 1024) return bytes + " B";
        if (bytes < 1048576) return (bytes / 1024).toFixed(1).replace(/\.0$/, "") + " KB";
        return (bytes / 1048576).toFixed(1).replace(/\.0$/, "") + " MB";
    }

    function setCorResult(message, isError) {
        if (!corResult) return;
        corResult.textContent = message || "";
        corResult.classList.toggle("is-error", !!isError);
    }

    function seenRowsText(rows) {
        return (rows || [])
            .slice(0, 6)
            .map(function (row) {
                var code = (row.code || "").trim();
                var title = (row.title || "").trim();
                if (code && title) return code + " — " + title;
                return code || title;
            })
            .filter(Boolean)
            .join("; ");
    }

    function showCorEmpty() {
        if (corEmpty) corEmpty.classList.remove("hidden");
        if (corFileState) corFileState.classList.add("hidden");
    }

    function showCorFile(file) {
        if (corEmpty) corEmpty.classList.add("hidden");
        if (corFileState) corFileState.classList.remove("hidden");
        if (corFileName) corFileName.textContent = file.name;
        if (corFileExt) {
            var ext = (file.name.split(".").pop() || "").toUpperCase().slice(0, 4);
            corFileExt.textContent = ext || "FILE";
        }
        if (corFileStatus) {
            var size = formatSize(file.size);
            corFileStatus.textContent = (size ? size + " · " : "") + "Reading automatically…";
        }
    }

    function applyIdentity(identity) {
        identity = identity || {};
        setValue("id_first_name", identity.first_name);
        setValue("id_last_name", identity.last_name);
        setValue("id_middle_name", identity.middle_name);
        setValue("id_suffix", identity.suffix);
        setValue("id_student_number", identity.student_number);
    }

    function renderDetectedCourses(courses) {
        if (!detectedList) return;
        var store = document.getElementById("detected-courses-store");
        if (store) {
            store.innerHTML = "";
            (courses || []).forEach(function (c) {
                var input = document.createElement("input");
                input.type = "hidden";
                input.name = "courses";
                input.value = String(c.id);
                store.appendChild(input);
            });
        }
        if (!courses || !courses.length) {
            detectedList.innerHTML =
                '<p class="detected-courses__empty">Upload your COR — your courses will appear here.</p>';
            return;
        }
        detectedList.innerHTML = courses
            .map(function (c) {
                var badge =
                    c.confidence && c.confidence !== "high"
                        ? '<span class="detected-courses__badge">check</span>'
                        : "";
                return (
                    '<div class="detected-courses__row">' +
                    '<span class="course-chip">' + escHtml(c.code) + "</span>" +
                    '<span class="detected-courses__name">' + escHtml(c.name || "") + "</span>" +
                    badge +
                    "</div>"
                );
            })
            .join("");
    }

    function resetAnalysis() {
        analyzed = false;
        renderDetectedCourses([]);
        applyIdentity({});
        setValue("id_is_irregular", "0");
        setValue("id_year_level", "");
        setValue("id_section", "");
        if (facultyPicker) facultyPicker.style.display = "none";
        if (window.ExamiQSignupFaculty && window.ExamiQSignupFaculty.unlock) {
            window.ExamiQSignupFaculty.unlock();
        }
    }

    function clearCorFile() {
        if (corFileInput) {
            try {
                corFileInput.value = "";
            } catch (e) { /* ignore */ }
        }
        resetAnalysis();
        setCorResult("", false);
        showCorEmpty();
    }

    function analyzeCor() {
        if (!corFileInput || !corFileInput.files || !corFileInput.files.length) return;
        if (!analyzeUrl || analyzing) return;
        analyzing = true;
        resetAnalysis();
        setCorResult("Reading your COR automatically…", false);
        if (corFileStatus) corFileStatus.textContent = "Reading automatically…";
        var fd = new FormData();
        fd.append("cor_file", corFileInput.files[0]);
        var csrfInput = signupForm ? signupForm.querySelector("input[name=csrfmiddlewaretoken]") : null;
        fetch(analyzeUrl, {
            method: "POST",
            headers: {
                Accept: "application/json",
                "X-CSRFToken": csrfInput ? csrfInput.value : "",
            },
            body: fd,
            credentials: "same-origin",
        })
            .then(function (r) {
                return r.json().catch(function () {
                    return { error: "We could not read that file. Try a clearer copy." };
                });
            })
            .then(function (data) {
                analyzing = false;
                if (data.error) {
                    setCorResult(data.error, true);
                    return;
                }
                if (data.program_mismatch) {
                    var seen = seenRowsText(data.rows || data.unmatched || []);
                    setCorResult(
                        (seen ? "We read " + seen + ". " : "") +
                        "Those courses do not match the Bachelor of Secondary Education major in Mathematics program. Upload the COR for this program.",
                        true
                    );
                    return;
                }
                var matched = data.matched || [];
                if (!matched.length) {
                    var rows = seenRowsText(data.rows || data.unmatched || []);
                    setCorResult(
                        rows
                            ? "We read " + rows + ", but could not match them to this program. Upload a clearer copy."
                            : "We could not read any courses from that COR. Upload a clearer PDF or photo.",
                        true
                    );
                    return;
                }
                var identity = data.identity || {};
                if (!identity.student_number || !identity.first_name || !identity.last_name) {
                    setCorResult(
                        "We found your courses but could not read your name or student number. Upload a clearer copy.",
                        true
                    );
                    return;
                }
                analyzed = true;
                applyIdentity(identity);
                setValue("id_is_irregular", data.cor_type === "irregular" ? "1" : "0");
                setValue("id_year_level", (data.suggested_year_level || {}).id || "");
                setValue("id_section", "");
                var courses = matched.map(function (m) {
                    return { id: m.subject_id, code: m.code, name: m.name, confidence: m.confidence };
                });
                renderDetectedCourses(courses);
                if (window.ExamiQSignupFaculty && window.ExamiQSignupFaculty.setDetectedCourses) {
                    window.ExamiQSignupFaculty.setDetectedCourses(courses);
                }
                if (data.cor_type === "irregular") {
                    if (window.ExamiQSignupFaculty && window.ExamiQSignupFaculty.unlock) {
                        window.ExamiQSignupFaculty.unlock();
                    }
                    if (facultyPicker) facultyPicker.style.display = "";
                } else if (facultyPicker) {
                    facultyPicker.style.display = "none";
                }
                if (corFileStatus) corFileStatus.textContent = "Details found";
                var typeLabel = data.cor_type === "irregular" ? "Irregular" : "Regular";
                var details = [identity.full_name, identity.student_number, typeLabel];
                if (data.suggested_year_level && data.suggested_year_level.name) {
                    details.push(data.suggested_year_level.name);
                }
                if (identity.section_label) details.push("Section " + identity.section_label);
                setCorResult(
                    "Details found: " + details.filter(Boolean).join(" · ") +
                    ". " + matched.length + " course" + (matched.length > 1 ? "s" : "") + " detected.",
                    false
                );
            })
            .catch(function () {
                analyzing = false;
                setCorResult(
                    "We could not read that COR. Upload a clearer PDF or photo and try again.",
                    true
                );
            });
    }

    if (corFileInput) {
        corFileInput.classList.add("sr-only");
        corFileInput.addEventListener("change", function () {
            if (corFileInput.files && corFileInput.files.length) {
                showCorFile(corFileInput.files[0]);
                analyzeCor();
            } else {
                resetAnalysis();
                showCorEmpty();
            }
        });
    }
    if (corZone) {
        ["dragenter", "dragover"].forEach(function (evt) {
            corZone.addEventListener(evt, function (e) {
                e.preventDefault();
                corZone.classList.add("is-dragover");
            });
        });
        ["dragleave", "drop"].forEach(function (evt) {
            corZone.addEventListener(evt, function (e) {
                e.preventDefault();
                corZone.classList.remove("is-dragover");
            });
        });
        corZone.addEventListener("drop", function (e) {
            var files = e.dataTransfer && e.dataTransfer.files;
            if (files && files.length && corFileInput) {
                try {
                    var dt = new DataTransfer();
                    dt.items.add(files[0]);
                    corFileInput.files = dt.files;
                } catch (err) { /* ignore */ }
                showCorFile(files[0]);
                analyzeCor();
            }
        });
    }
    if (corFileClear) corFileClear.addEventListener("click", clearCorFile);
    if (corSwitchFile) {
        corSwitchFile.addEventListener("click", function () {
            if (corFileInput) corFileInput.click();
        });
    }

    if (signupForm) {
        signupForm.addEventListener("submit", function (e) {
            if (!corFileInput || !corFileInput.files || !corFileInput.files.length) {
                e.preventDefault();
                setCorResult("Attach your COR first.", true);
                return false;
            }
            if (!analyzed) {
                e.preventDefault();
                setCorResult("Wait for the automatic COR check to finish.", true);
                return false;
            }
        });
    }

    resetAnalysis();
})();
