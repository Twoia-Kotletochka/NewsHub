import "./style.css"
import "./sources.css"
import "./panel.css"
const el = (s: string) => document.querySelector<HTMLElement>(s)
const all = (s: string) => Array.from(document.querySelectorAll<HTMLElement>(s))
function search() {
  const form = el("#search")
  if (!form) return
  form.hidden = false
  form.classList.toggle("opened")
  form.querySelector("input[name=q]")?.focus()
}
document.addEventListener("keydown", (e) => {
  if (e.ctrlKey && e.key.toLowerCase() === "k") {
    e.preventDefault()
    search()
  }
  if (e.key === "Escape") {
    document.body.classList.remove("show")
    el("#search")?.classList.remove("opened")
  }
})
all("[data-menu]").forEach(
  (b) => (b.onclick = () => document.body.classList.toggle("show")),
)
all("[data-theme]").forEach(
  (b) =>
    (b.onclick = () => {
      localStorage.theme = document.documentElement.classList.toggle("light")
        ? "light"
        : "dark"
    }),
)
all("[data-search]").forEach((b) => (b.onclick = search))
all("[data-period]").forEach(
  (b) => (b.onchange = () => b.closest("form")?.requestSubmit()),
)
all("[data-filters]").forEach(
  (b) =>
    (b.onclick = () => {
      const form = el(".filters")!
      form.hidden = !form.hidden
    }),
)
all("[data-confirm]").forEach(
  (f) => (f.onsubmit = () => confirm(f.dataset.confirm)),
)
for (const button of document.querySelectorAll<HTMLButtonElement>(
  "[data-all]",
)) {
  const form = button.form!
  const boxes = Array.from(
    form.querySelectorAll<HTMLInputElement>('input[name="ids"]'),
  )
  const update = () => {
    const selected = boxes.every((box) => box.checked)
    button.textContent = selected ? "Снять выбор" : "Выбрать все"
  }
  button.onclick = () => {
    const check = boxes.some((box) => !box.checked)
    boxes.forEach((box) => (box.checked = check))
    update()
  }
  form.addEventListener("change", update)
  window.addEventListener("pageshow", update)
}
for (const key of ["title", "body"]) {
  const input = document.querySelector<HTMLInputElement>(
    "[data-editor] [name=" + key + "]",
  )
  if (input)
    input.oninput = () =>
      all("[data-" + key + "]").forEach((t) => (t.textContent = input.value))
}
let index = 0
const slides = all(".slide")
all("[data-slide]").forEach(
  (b) =>
    (b.onclick = () => {
      index = (index + Number(b.dataset.slide) + slides.length) % slides.length
      slides.forEach((slide, i) => (slide.hidden = i !== index))
      all(".dot").forEach((dot, i) =>
        dot.classList.toggle("active", i === index),
      )
    }),
)
all("[data-restore]").forEach((button) => {
  button.onclick = () => {
    const input = document.querySelector<HTMLTextAreaElement>(
      'textarea[name="' + button.dataset.restore + '"]',
    )
    if (input) {
      input.value = button.parentElement!.querySelector("p")!.textContent || ""
      input.focus()
    }
  }
})

for (const input of document.querySelectorAll<HTMLInputElement>(
  ".file-field input",
)) {
  const name = input.parentElement!.querySelector<HTMLElement>(".file-name")!
  const hint = name.textContent
  const update = () => {
    const file = input.files?.[0]
    name.textContent = file?.name ?? hint
    input.title = file?.name ?? input.getAttribute("aria-label") ?? ""
  }
  input.addEventListener("change", update)
  window.addEventListener("pageshow", update)
}

const editor = el("[data-editor]")
if (editor) {
  const items = all('[name="items"]')
  const filter = editor.querySelector<HTMLInputElement>("[data-event-filter]")!
  filter.oninput = () => {
    const term = filter.value.trim().toLowerCase()
    for (const item of items) {
      const label = item.closest("label")!
      label.hidden = !label.textContent?.toLowerCase().includes(term)
    }
  }
  const refresh = () => {
    const selected = items.filter((input) => input.matches(":checked")).length
    el("[data-count]")!.textContent = "Выбрано · " + selected
    const blocked =
      !editor.querySelector('[name="targets"]:checked') ||
      !!editor.querySelector("[data-preview-only]:checked")
    el("[data-blocked]")!.hidden = !blocked
    editor.querySelector<HTMLButtonElement>('[value="publish"]')!.disabled =
      blocked || !selected
    all("[data-recipient]").forEach((row) => {
      row.hidden = !editor.querySelector(
        '[name="targets"][value="' + row.dataset.recipient + '"]:checked',
      )
    })
    el("[data-no-recipient]")!.hidden = !!editor.querySelector(
      "[data-recipient]:not([hidden])",
    )
  }
  editor.addEventListener("change", refresh)
  window.addEventListener("pageshow", refresh)
  refresh()
}

// Keep the submitter enabled so its action remains in the submitted form.
document.addEventListener("submit", (event) => {
  const button = event.submitter
  if (event.defaultPrevented || !(button instanceof HTMLButtonElement)) return
  if (
    ![
      "verify",
      "check_bot",
      "summary",
      "probe",
      "trial",
      "simulate",
      "backup",
    ].includes(button.value)
  )
    return
  if (button.hasAttribute("aria-busy")) {
    event.preventDefault()
    return
  }
  button.setAttribute("aria-busy", "true")
})
window.addEventListener("pageshow", () => {
  all("button[aria-busy]").forEach((button) =>
    button.removeAttribute("aria-busy"),
  )
})
