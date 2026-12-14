import "./style.css"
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
all("[data-all]").forEach(
  (b) =>
    (b.onclick = () => {
      const boxes = Array.from(
        b
          .closest("form")!
          .querySelectorAll<HTMLInputElement>("input[type=checkbox]"),
      )
      const yes = boxes.some((v) => !v.checked)
      boxes.forEach((v) => (v.checked = yes))
      b.textContent = yes ? "Снять выбор" : "Выбрать все"
    }),
)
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
