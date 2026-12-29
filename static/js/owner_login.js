"use strict";

document.getElementById("ownerLogin").addEventListener("submit", async function(e) {
  e.preventDefault();
  const btn = document.getElementById("loginBtn");
  const message = document.getElementById("message");
  btn.disabled = true;
  message.textContent = "";

  try {
    const response = await fetch("/api/admin/login", {
      method: "POST",
      credentials: "same-origin",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        email: document.getElementById("email").value,
        password: document.getElementById("password").value
      })
    });

    if (!response.ok) {
      const data = await response.json();
      throw new Error(data.message || "Sign-in failed.");
    }

    location.replace("/admin");
  } catch (error) {
    message.textContent = error.message;
    document.getElementById("password").value = "";
  } finally {
    btn.disabled = false;
  }
});
