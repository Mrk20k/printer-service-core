/* SPDX-License-Identifier: AGPL-3.0-or-later */
const button = document.getElementById("copy-key");
if (button) button.addEventListener("click", async () => {
    const field = document.getElementById("new-key");
    try {
        await navigator.clipboard.writeText(field.value);
        button.textContent = "Skopiowano";
    } catch {
        field.focus(); field.select();
        button.textContent = "Użyj Ctrl+C";
    }
});
