/* Copyright: Anki Software, LLC and contributors
License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html */

import { api, h, toast } from "./app.js";

// Fields are HTML, and may come from decks made by others. Only markup on these
// lists is shown for visual editing. A field that contains anything else is opened
// as HTML source instead, so that nothing is lost when it's saved.
const TAGS = new Set(
    ("a b blockquote br center code div em font h1 h2 h3 h4 h5 h6 hr i img li ol p pre s small span"
        + " strike strong sub sup table tbody td tfoot th thead tr u ul").split(" "),
);
const ATTRIBUTES = new Set(
    "align alt border class color colspan dir face height href lang rowspan size src style title valign width"
        .split(" "),
);
const UNSAFE_STYLE = /url|position|expression|import|z-index|\\/i;

function parse(html) {
    return new DOMParser().parseFromString(html, "text/html").body;
}

function isSafe(body) {
    return [...body.querySelectorAll("*")].every((element) =>
        TAGS.has(element.localName)
        && [...element.attributes].every(({ name, value }) =>
            ATTRIBUTES.has(name)
            && !(name === "style" && UNSAFE_STYLE.test(value))
            && !(name === "href" && !/^(https?:|mailto:)/i.test(value.trim()))
        )
    );
}

const isLocal = (src) => !/^([a-z][a-z0-9+.-]*:|\/)/i.test(src);

/** createEditor() returns the fields' inputs, with their values as HTML. */
export function createEditor(fields, cardToken, isCloze) {
    const mediaBase = `/card/${cardToken}/`;
    let active = null;

    function createField({ name, value }, index) {
        const id = `field-${index}`;
        const labelId = `${id}-label`;
        const holder = h("div");
        const body = parse(value);
        let changed = false;
        let source = null;
        let rich = null;

        function read() {
            if (!changed) {
                return value;
            }
            if (source) {
                return source.value;
            }
            const copy = rich.cloneNode(true);
            for (const image of copy.querySelectorAll("img[data-src]")) {
                image.setAttribute("src", image.dataset.src);
                image.removeAttribute("data-src");
            }
            const html = copy.innerHTML;
            // browsers leave a line break in an emptied field
            return html === "<br>" || html === "<div><br></div>" ? "" : html;
        }

        function showSource(html) {
            rich = null;
            source = h("textarea", { "aria-labelledby": labelId, rows: 4, value: html });
            source.addEventListener("input", () => (changed = true));
            source.addEventListener("focus", () => (active = field));
            holder.replaceChildren(source);
        }

        function showRich(content) {
            source = null;
            rich = h("div", {
                class: "rich",
                contenteditable: "true",
                role: "textbox",
                "aria-multiline": "true",
                "aria-labelledby": labelId,
                dir: "auto",
            });
            for (const image of content.querySelectorAll("img")) {
                const src = image.getAttribute("src") ?? "";
                if (isLocal(src)) {
                    let fileName = src;
                    try {
                        fileName = decodeURIComponent(src);
                    } catch {
                        // a literal percent sign
                    }
                    image.dataset.src = src;
                    image.setAttribute("src", mediaBase + encodeURIComponent(fileName));
                }
            }
            rich.append(...document.importNode(content, true).childNodes);
            rich.addEventListener("input", () => (changed = true));
            rich.addEventListener("focus", () => (active = field));
            rich.addEventListener("paste", (event) => {
                event.preventDefault();
                const [file] = event.clipboardData.files;
                if (file) {
                    upload(file, field);
                } else {
                    document.execCommand("insertText", false, event.clipboardData.getData("text/plain"));
                }
            });
            rich.addEventListener("drop", (event) => {
                event.preventDefault();
                const [file] = event.dataTransfer.files;
                if (file) {
                    upload(file, field);
                }
            });
            holder.replaceChildren(rich);
        }

        const field = {
            read,
            focus: () => (rich ?? source).focus(),
            toggleSource() {
                const html = read();
                if (rich) {
                    showSource(html);
                } else {
                    const content = parse(html);
                    if (!isSafe(content)) {
                        toast("Bu alan özel HTML içeriyor, yalnızca kaynak olarak düzenlenebilir.");
                        return;
                    }
                    showRich(content);
                }
                field.focus();
            },
            insert(html) {
                field.focus();
                changed = true;
                if (source) {
                    source.setRangeText(html, source.selectionStart, source.selectionEnd, "end");
                } else {
                    const nodes = parse(html);
                    for (const image of nodes.querySelectorAll("img")) {
                        image.dataset.src = image.getAttribute("src");
                        image.src = mediaBase + image.dataset.src;
                    }
                    document.execCommand("insertHTML", false, nodes.innerHTML);
                }
            },
            wrap(before, after) {
                field.focus();
                changed = true;
                if (source) {
                    const { selectionStart: start, selectionEnd: end } = source;
                    source.setRangeText(before + source.value.slice(start, end) + after, start, end, "end");
                    return;
                }
                const selection = getSelection();
                const range = selection.getRangeAt(0);
                const content = range.extractContents();
                const last = document.createTextNode(after);
                const fragment = document.createDocumentFragment();
                fragment.append(before, content, last);
                range.insertNode(fragment);
                selection.collapse(last, 0);
            },
            get isRich() {
                return rich !== null;
            },
            element: h("div", { class: "field" }, h("label", { id: labelId }, name), holder),
        };

        if (isSafe(body)) {
            showRich(body);
        } else {
            showSource(value);
        }
        return field;
    }

    async function upload(file, field) {
        const form = new FormData();
        form.append("file", file, file.name || "resim.png");
        try {
            const { name } = await api("POST", "media", form);
            if (file.type.startsWith("image/")) {
                field.insert(`<img src="${encodeURIComponent(name)}">`);
            } else {
                field.insert(`[sound:${name.replaceAll("&", "&amp;").replaceAll("<", "&lt;")}]`);
            }
        } catch (error) {
            toast(error.message);
        }
    }

    const items = fields.map(createField);
    active = items[0];

    function tool(label, title, action) {
        return h(
            "button",
            {
                type: "button",
                title,
                "aria-label": title,
                // keep the selection in the field
                onmousedown: (event) => event.preventDefault(),
                onclick: action,
            },
            label,
        );
    }

    const format = (command, tag) => () => {
        if (active.isRich) {
            active.focus();
            document.execCommand(command);
        } else {
            active.wrap(`<${tag}>`, `</${tag}>`);
        }
    };

    const picker = h("input", { type: "file", accept: "image/*,audio/*,video/*", hidden: true });
    picker.addEventListener("change", () => {
        const [file] = picker.files;
        if (file) {
            upload(file, active);
        }
        picker.value = "";
    });

    const element = h(
        "div",
        {},
        h(
            "div",
            { class: "tools", role: "toolbar", "aria-label": "Biçimlendirme" },
            tool(h("b", {}, "K"), "Kalın", format("bold", "b")),
            tool(h("i", {}, "E"), "Eğik", format("italic", "i")),
            tool(h("u", {}, "A"), "Altı çizili", format("underline", "u")),
            tool("Dosya", "Resim veya ses ekle", () => picker.click()),
            isCloze && tool("[...]", "Seçimi boşluk doldurma yap", () => {
                const numbers = items.flatMap((item) =>
                    [...item.read().matchAll(/\{\{c(\d+)::/g)].map((match) => Number(match[1]))
                );
                active.wrap(`{{c${Math.max(0, ...numbers) + 1}::`, "}}");
            }),
            tool("HTML", "HTML kaynağını aç veya kapat", () => active.toggleSource()),
        ),
        picker,
        items.map((item) => item.element),
    );

    return {
        element,
        values: () => items.map((item) => item.read()),
        focus: () => items[0].focus(),
    };
}
