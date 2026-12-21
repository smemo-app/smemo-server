/* Globale Personen (Plan 06): in den Einstellungen anlegen, umbenennen, zusammenführen, löschen. */
(function () {
  "use strict";
  const S = window.Smemo;
  const list = document.getElementById("person-list");
  const form = document.getElementById("person-form");
  const nameInput = document.getElementById("person-name");
  const hint = document.getElementById("person-hint");
  const mergeButton = document.getElementById("merge-button");
  if (!list) return;
  const selected = new Set();

  function updateMerge() {
    if (mergeButton) mergeButton.disabled = selected.size < 1;
  }

  function render(people) {
    list.replaceChildren();
    if (!people.length) {
      list.appendChild(S.el("p", { class: "muted", text: S.t("people.none") }));
      return;
    }
    const table = S.el("table");
    table.appendChild(S.el("thead", {}, S.el("tr", {},
      S.el("th", { text: "" }),
      S.el("th", { text: S.t("people.name") }),
      S.el("th", { text: S.t("people.sessions") }),
      S.el("th", { text: S.t("people.talk_time") }),
      S.el("th", { text: "" })
    )));
    const body = S.el("tbody");
    people.forEach(function (person) {
      const check = S.el("input", {
        type: "checkbox",
        onChange: function (event) {
          if (event.target.checked) selected.add(person.id); else selected.delete(person.id);
          updateMerge();
        },
      });
      body.appendChild(S.el("tr", {},
        S.el("td", {}, check),
        S.el("td", { text: person.name || S.t("people.unnamed") }),
        S.el("td", { text: String(person.sessions || 0) }),
        S.el("td", { text: S.formatDuration(person.duration_ms || 0) }),
        S.el("td", {}, S.el("div", { class: "row" },
          S.el("button", {
            class: "button ghost", type: "button", text: S.t("common.rename"),
            onclick: function () { rename(person); },
          }),
          S.el("button", {
            class: "button danger", type: "button", text: S.t("common.delete"),
            onclick: function () { remove(person); },
          })
        ))
      ));
    });
    table.appendChild(body);
    list.appendChild(table);
  }

  async function load() {
    try {
      const data = await S.api("/api/people");
      render(data.people || []);
    } catch (error) {
      list.replaceChildren(S.el("p", { class: "error-line", text: error.message }));
    }
  }

  async function rename(person) {
    const name = window.prompt(S.t("people.new_name"), person.name || "");
    if (!name) return;
    try {
      await S.jsonPost("/api/people/" + person.id, { name: name.trim() }, "PATCH");
      S.toast(S.t("common.saved"), "ok");
      load();
    } catch (error) { S.toast(error.message, "error"); }
  }

  async function remove(person) {
    if (!window.confirm(S.t("people.confirm_delete").replace("{name}", person.name || ""))) return;
    try {
      await S.api("/api/people/" + person.id, { method: "DELETE" });
      S.toast(S.t("people.deleted"), "ok");
      load();
    } catch (error) { S.toast(error.message, "error"); }
  }

  if (form) form.addEventListener("submit", async function (event) {
    event.preventDefault();
    const name = nameInput.value.trim();
    if (!name) { if (hint) hint.textContent = S.t("people.name_required"); return; }
    try {
      await S.jsonPost("/api/people", { name: name });
      nameInput.value = "";
      if (hint) hint.textContent = "";
      load();
    } catch (error) { if (hint) hint.textContent = error.message; }
  });

  if (mergeButton) mergeButton.addEventListener("click", async function () {
    const ids = Array.from(selected);
    if (ids.length < 2) { S.toast(S.t("people.choose_two"), "error"); return; }
    const target = window.prompt(
      S.t("people.merge_prompt"),
      ""
    );
    if (target === null) return;
    try {
      const data = await S.api("/api/people");
      const match = (data.people || []).find(function (p) {
        return (p.name || "").toLowerCase() === target.trim().toLowerCase();
      });
      if (!match) { S.toast(S.t("people.target_not_found"), "error"); return; }
      const sources = ids.filter(function (id) { return id !== match.id; });
      await S.jsonPost("/api/people/merge", { source_ids: sources, target_id: match.id });
      S.toast(S.t("people.merged"), "ok");
      selected.clear();
      updateMerge();
      load();
    } catch (error) { S.toast(error.message, "error"); }
  });

  load();
})();
