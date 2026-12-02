(() => {
    const form = document.getElementById("certificate-selection");
    if (!form) return;

    const scope = document.getElementById("certificate-scope");
    const count = document.getElementById("certificate-selection-count");
    const clear = document.getElementById("certificate-selection-clear");
    const boxes = Array.from(document.querySelectorAll('input[type="checkbox"][form="certificate-selection"][name="ids"]'));
    const visibleIds = new Set(boxes.map(box => box.value));
    const key = "certificate-selection:" + window.location.pathname;
    const filter = JSON.stringify(["status", "search", "revision"].map(name => form.elements[name].value));
    const selected = new Set();

    try {
        const saved = JSON.parse(sessionStorage.getItem(key));
        sessionStorage.removeItem(key);
        if (saved && saved.filter === filter) {
            saved.ids.forEach(id => selected.add(id));
            scope.value = saved.scope;
        }
    } catch {
        // The form still works on the current page when browser storage is unavailable.
    }

    function updateCount() {
        const total = Number(form.dataset.total);
        count.textContent = scope.value === "all" ? Math.max(0, total - selected.size) : selected.size;
    }

    boxes.forEach(box => {
        box.checked = selected.has(box.value);
        box.addEventListener("change", () => {
            if (box.checked) selected.add(box.value);
            else selected.delete(box.value);
            updateCount();
        });
    });
    scope.addEventListener("change", () => {
        selected.clear();
        boxes.forEach(box => { box.checked = false; });
        updateCount();
    });
    clear.addEventListener("click", () => {
        scope.value = "checked";
        selected.clear();
        boxes.forEach(box => { box.checked = false; });
        updateCount();
    });

    document.querySelectorAll("[data-certificate-page]").forEach(link => {
        link.addEventListener("click", event => {
            if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
            try {
                sessionStorage.setItem(key, JSON.stringify({
                    filter, scope: scope.value, ids: Array.from(selected),
                }));
            } catch {
                // Storage may be disabled in this tab.
            }
        });
    });
    form.addEventListener("submit", () => {
        form.querySelectorAll("[data-certificate-selected]").forEach(input => input.remove());
        selected.forEach(id => {
            if (visibleIds.has(id)) return;
            const input = document.createElement("input");
            input.type = "hidden";
            input.name = "ids";
            input.value = id;
            input.dataset.certificateSelected = "";
            form.append(input);
        });
    });

    count.parentElement.hidden = false;
    clear.hidden = false;
    updateCount();
})();