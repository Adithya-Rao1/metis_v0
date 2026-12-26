// Contact form: POST /contact, which mails the message to the Metis team.
import { say } from "./chrome.js";
import { addSiteNotices } from "./site_notices.js";
import { describeError, post } from "./api.js";

addSiteNotices();
const form = document.getElementById("contact");
const msg = document.getElementById("ct-msg");
const send = document.getElementById("ct-send");

form.addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const v = Object.fromEntries(new FormData(form).entries());
  for (const k of ["name", "email", "subject", "message"]) v[k] = (v[k] || "").trim();
  if (!v.name || !v.email || !v.subject || !v.message) { say(msg, "Fill in your name, email, subject and message.", "error"); return; }
  if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(v.email)) { say(msg, "Enter a valid email address.", "error"); return; }
  send.disabled = true;
  say(msg, "Sending...", "ok");
  try {
    await post("/contact", { name: v.name, email: v.email, organization: (v.organization || "").trim(), subject: v.subject, message: v.message, website: v.website || "" });
    form.reset();
    say(msg, "Message sent. We will reply to the email address you gave.", "ok");
  } catch (e) {
    say(msg, describeError(e).message, "error");
  } finally {
    send.disabled = false;
  }
});
