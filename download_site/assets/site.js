/* SPDX-License-Identifier: AGPL-3.0-or-later */
"use strict";
const button = document.getElementById("download-button");
const status = document.getElementById("form-status");
const form = document.getElementById("download-form");
window.captchaReady = () => {
    button.disabled = false;
    status.textContent = "Weryfikacja zakończona.";
};
window.captchaExpired = () => {
    button.disabled = true;
    status.textContent = "Weryfikacja wygasła. Potwierdź ponownie.";
};
window.captchaError = () => {
    button.disabled = true;
    status.textContent = "Nie udało się przeprowadzić weryfikacji. Odśwież stronę.";
};
form.addEventListener("submit", () => {
    button.disabled = true;
    status.textContent = "Pobieranie… Jeżeli się nie rozpocznie, odśwież stronę.";
});
