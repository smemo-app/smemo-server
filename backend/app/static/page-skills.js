/* Chat-Skills verwalten (eigene + globale). */
(function () {
  "use strict";
  const S = window.Smemo;
  const list = document.getElementById("skill-list");
  const form = document.getElementById("skill-form");
  if (!list || !form) return;
  const keyInput = document.getElementById("skill-key");
  const titleInput = document.getElementById("skill-title");
  const descInput = document.getElementById("skill-description");
  const instrInput = document.getElementById("skill-instruction");
  const globalWrap = document.getElementById("skill-global-wrap");
  const globalBox = document.getElementById("skill-global");
  const submit = document.getElementById("skill-submit");
  const cancel = document.getElementById("skill-cancel");
  const hint = document.getElementById("skill-hint");
  let skills = [];
  let editingKey = "";

  async function loadMe() {
    try {
      const status = await S.api("/api/auth/me");
      const admin = !!(status && status.user && status.user.role === "admin") || (status && status.multi_user === false);
      if (globalWrap) globalWrap.classList.toggle("hidden", !admin);
    } catch (error) {
      if (globalWrap) globalWrap.classList.add("hidden");
    }
  }

  async function load() {
    try {
      const data = await S.api("/api/chat/skills");
      skills = data.skills || [];
      render();
    } catch (error) {
      list.replaceChildren(S.el("p", { class: "error-line", text: error.message }));
    }
  }

  function render() {
    list.replaceChildren();
    if (!skills.length) {
      list.appendChild(S.el("p", { class: "muted", text: S.t("skills.none") }));
      return;
    }
    const table = S.el("table");
    table.appendChild(S.el("thead", {}, S.el("tr", {},
      S.el("th", { text: S.t("skills.name") }),
      S.el("th", { text: S.t("settings.key") }),
      S.el("th", { text: S.t("settings.kind") }),
      S.el("th", { text: "" })
    )));
    const body = S.el("tbody");
    skills.forEach(function (skill) {
      const art = skill.source === "builtin" ? S.t("skills.type_builtin") : (skill.global ? S.t("skills.type_global") : S.t("skills.type_own"));
      const actions = S.el("div", { class: "row" });
      if (skill.editable) {
        actions.appendChild(S.el("button", { class: "button ghost", type: "button", text: S.t("common.edit"), onclick: function () { startEdit(skill); } }));
        actions.appendChild(S.el("button", { class: "button danger", type: "button", text: S.t("common.delete"), onclick: function () { remove(skill); } }));
      }
      body.appendChild(S.el("tr", {},
        S.el("td", {}, S.el("strong", { text: skill.title }), S.el("div", { class: "muted", text: skill.description || "" })),
        S.el("td", {}, S.el("code", { text: skill.key })),
        S.el("td", {}, S.el("span", { class: skill.global ? "badge badge-ok" : "badge", text: art })),
        S.el("td", {}, actions)
      ));
    });
    table.appendChild(body);
    list.appendChild(table);
  }

  function startEdit(skill) {
    editingKey = skill.key;
    keyInput.value = skill.key;
    keyInput.disabled = true;
    titleInput.value = skill.title || "";
    descInput.value = skill.description || "";
    instrInput.value = skill.instruction || "";
    globalBox.checked = !!skill.global;
    cancel.classList.remove("hidden");
    submit.textContent = S.t("settings.update");
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  function resetForm() {
    editingKey = "";
    keyInput.disabled = false;
    form.reset();
    hint.textContent = "";
    cancel.classList.add("hidden");
    submit.textContent = S.t("skills.submit");
  }

  async function remove(skill) {
    if (!window.confirm(S.t("skills.confirm_delete").replace("{title}", skill.title))) return;
    try {
      await S.api("/api/chat/skills/" + encodeURIComponent(skill.key), { method: "DELETE" });
      S.toast(S.t("skills.deleted"), "ok");
      load();
    } catch (error) { S.toast(error.message, "error"); }
  }

  form.addEventListener("submit", async function (event) {
    event.preventDefault();
    const payload = {
      key: keyInput.value.trim(),
      title: titleInput.value.trim(),
      description: descInput.value.trim(),
      instruction: instrInput.value,
      is_global: !!globalBox.checked,
    };
    if (!payload.key || !payload.title || payload.instruction.trim().length < 3) {
      hint.textContent = S.t("skills.required");
      return;
    }
    try {
      if (editingKey) {
        await S.jsonPost(
          "/api/chat/skills/" + encodeURIComponent(editingKey), payload, "PATCH"
        );
      } else {
        await S.jsonPost("/api/chat/skills", payload);
      }
      S.toast(S.t("common.saved"), "ok");
      resetForm();
      load();
    } catch (error) {
      hint.textContent = error.message;
    }
  });

  if (cancel) cancel.addEventListener("click", resetForm);

  loadMe().then(load);
})();
