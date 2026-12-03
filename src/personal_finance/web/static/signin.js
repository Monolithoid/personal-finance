"use strict";
// Shows the Google button, then trades the ID token for a session cookie.
(async () => {
  const message = document.getElementById("message");
  const fail = (text) => { message.textContent = text; };
  const detail = async (response) =>
    (await response.json().catch(() => ({}))).detail || "La connexion a échoué.";

  const response = await fetch("/auth/config");
  if (!response.ok) return fail(await detail(response));
  const { client_id, nonce } = await response.json();

  const script = document.createElement("script");
  script.src = "https://accounts.google.com/gsi/client";
  script.onerror = () => fail("Google est injoignable, rechargez la page.");
  script.onload = () => {
    google.accounts.id.initialize({
      client_id,
      nonce,
      callback: async ({ credential }) => {
        const login = await fetch("/auth/login", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ credential }),
        });
        if (login.ok) location.assign("/");
        else fail(await detail(login));
      },
    });
    google.accounts.id.renderButton(document.getElementById("google-button"), {
      theme: "filled_black",
      locale: "fr",
    });
  };
  document.head.append(script);
})();
