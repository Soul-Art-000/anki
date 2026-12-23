/* Copyright: Anki Software, LLC and contributors
License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html */

import { classesScreen, classScreen } from "./classes.js";
import { createEditor } from "./editor.js";

const main = document.getElementById("main");
let session = { user: null };
// called when leaving a screen
let cleanup = null;
// incremented on navigation, so that late responses don't draw over a newer screen
let screenId = 0;

export function studentPicker() {
    return session.student_picker;
}

/** False once the user has moved on to another screen. */
export function isCurrent(id) {
    return id === screenId;
}

// Helpers
////////////////////////////////////////////////////////////////////////////

export function h(tag, props = {}, ...children) {
    const element = document.createElement(tag);
    for (const [key, value] of Object.entries(props)) {
        if (value === null || value === undefined || value === false) {
            continue;
        }
        if (key.startsWith("on")) {
            element.addEventListener(key.slice(2), value);
        } else if (key === "value") {
            element.value = value;
        } else {
            element.setAttribute(key, value === true ? "" : value);
        }
    }
    // text is always added as text, never parsed as HTML
    element.append(...children.flat(Infinity).filter((c) => c !== null && c !== undefined && c !== false));
    return element;
}

const SVG = "http://www.w3.org/2000/svg";
// the marks in the corners of the deck cards: star, heart, bolt, leaf, moon
const PIPS = [
    "M12 1.5l3.2 6.9 7.3.9-5.4 5.1 1.4 7.4L12 18.2l-6.5 3.6 1.4-7.4L1.5 9.3l7.3-.9z",
    "M12 21.5C5 16 1.5 12.5 1.5 8.2 1.5 5 4 2.8 6.9 2.8c2.1 0 4 1.2 5.1 3.2 1.1-2 3-3.2 5.1-3.2 2.9 0 5.4 2.2 5.4 5.4 0 4.3-3.5 7.8-10.5 13.3z",
    "M14 1L3.5 14H11l-1.5 9L20.5 9.5H13z",
    "M3 21C2 10 8 2.5 21.5 2.5 21.5 15 14.5 21 6.5 18.5L4.8 21z",
    "M14.5 1.5a10.5 10.5 0 1 0 8 14.5A9 9 0 0 1 14.5 1.5z",
];

function pip(index) {
    const svg = document.createElementNS(SVG, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("class", "pip");
    svg.setAttribute("aria-hidden", "true");
    const path = document.createElementNS(SVG, "path");
    path.setAttribute("d", PIPS[index % PIPS.length]);
    svg.append(path);
    return svg;
}

let toastTimer;
export function toast(text) {
    const element = document.getElementById("toast");
    element.textContent = text;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => (element.textContent = ""), 5000);
}

export async function api(method, path, body) {
    const isForm = body instanceof FormData;
    let response;
    try {
        response = await fetch(`/api/${path}`, {
            method,
            headers: isForm || body === undefined
                ? { "X-Requested-With": "anki" }
                : { "Content-Type": "application/json" },
            body: isForm || body === undefined ? body : JSON.stringify(body),
        });
    } catch {
        throw new Error("Sunucuya ulaşılamadı. Bağlantınızı kontrol edin.");
    }
    const data = await response.json().catch(() => ({ error: "Sunucu yanıtı okunamadı." }));
    if (!response.ok) {
        const error = new Error(data.error);
        error.code = data.code;
        if (data.code === "login_required" || data.code === "password_change_required") {
            await loadSession();
            route();
        }
        throw error;
    }
    return data;
}

/** Runs an action from a button or form, reporting errors and blocking double clicks. */
export async function run(event, action) {
    event.preventDefault();
    const target = event.currentTarget;
    const button = target.tagName === "FORM"
        ? target.querySelector("button:not([type=button])")
        : target;
    if (button.disabled) {
        return;
    }
    button.disabled = true;
    try {
        await action();
    } catch (error) {
        const place = target.tagName === "FORM" && target.querySelector(".error");
        if (place) {
            place.textContent = error.message;
        } else {
            toast(error.message);
        }
    } finally {
        button.disabled = false;
    }
}

export function input(name, label, props = {}) {
    const id = `f-${name}`;
    return [h("label", { for: id }, label), h("input", { id, name, required: true, ...props })];
}

function select(options, props = {}) {
    return h("select", props, options.map((o) => h("option", { value: o.id }, o.name)));
}

function errorLine() {
    return h("p", { class: "error", role: "alert" });
}

/** Shows a form in a dialog. The action receives the form data; a thrown error keeps it open. */
export function formDialog(title, fields, submitLabel, action, danger = false) {
    const dialog = h("dialog", { "aria-label": title });
    const form = h(
        "form",
        {
            onsubmit: (event) =>
                run(event, async () => {
                    await action(new FormData(form));
                    dialog.close();
                }),
        },
        h("h2", {}, title),
        fields,
        errorLine(),
        h(
            "div",
            { class: "row" },
            h("button", { class: danger ? "danger" : "primary" }, submitLabel),
            h("button", { type: "button", onclick: () => dialog.close() }, "Vazgeç"),
        ),
    );
    dialog.append(form);
    dialog.addEventListener("close", () => dialog.remove());
    document.body.append(dialog);
    dialog.showModal();
}

export function show(title, ...content) {
    document.title = `${title} - ${session.app_name}`;
    main.className = "";
    main.replaceChildren(...h("div", {}, h("h1", {}, title), ...content).childNodes);
}

// Accounts
////////////////////////////////////////////////////////////////////////////

async function loadSession() {
    session = await api("GET", "session");
}

function signedIn() {
    const home = session.user.is_staff ? "#/classes" : "#/";
    if ((location.hash || "#/") === home) {
        route();
    } else {
        location.hash = home;
    }
}

function fan() {
    return h(
        "div",
        { class: "fan", "aria-hidden": "true" },
        [1, 0, 2].map((i) => h("span", { class: `c${i}` }, pip(i))),
    );
}

function passwordLogin() {
    show("Giriş");
    main.replaceChildren(
        h(
            "form",
            {
                class: "panel narrow",
                onsubmit: (event) =>
                    run(event, async () => {
                        const data = new FormData(event.target);
                        session = await api("POST", "login", Object.fromEntries(data));
                        signedIn();
                    }),
            },
            fan(),
            h("h1", {}, session.student_picker ? "Öğretmen girişi" : session.app_name),
            input("username", "Kullanıcı adı", { autocomplete: "username", autocapitalize: "none" }),
            input("password", "Parola", { type: "password", autocomplete: "current-password" }),
            errorLine(),
            h(
                "div",
                { class: "row" },
                h("button", { class: "primary" }, "Giriş yap"),
                session.student_picker
                    && h("button", { type: "button", onclick: () => loginScreen(screenId) }, "Talebe girişi"),
            ),
            session.external_login_name
                && h("p", {}, `Öğretmenler ${session.external_login_name} kullanıcı adı ve parolasıyla girer.`),
            h("p", { class: "muted" }, "Hesabınız yoksa yöneticinizden isteyin."),
        ),
    );
}

async function loginScreen(id) {
    if (!session.student_picker) {
        passwordLogin();
        return;
    }
    const { classes } = await api("GET", "students");
    if (id !== screenId) {
        return;
    }
    const teacher = () => h("div", { class: "row" }, h("button", { onclick: passwordLogin }, "Öğretmen girişi"));

    function pickClass() {
        show(
            "Hangi sınıftasın?",
            h(
                "ul",
                { class: "decks" },
                classes.map((c, index) =>
                    c.students.length > 0
                    && h(
                        "li",
                        {},
                        h(
                            "button",
                            { class: `deck short pick c${index % PIPS.length}`, onclick: () => pickName(c, index) },
                            pip(index),
                            h("strong", {}, c.name),
                            pip(index),
                        ),
                    )
                ),
            ),
            teacher(),
        );
        main.className = "wide";
    }

    function pickName(c, index) {
        show(
            "Adını seç",
            h(
                "ul",
                { class: "names" },
                c.students.map((student) =>
                    h(
                        "li",
                        {},
                        h("button", {
                            class: `c${index % PIPS.length}`,
                            onclick: (event) =>
                                run(event, async () => {
                                    session = await api("POST", "student-login", { id: student.id });
                                    signedIn();
                                }),
                        }, student.name),
                    )
                ),
            ),
            h("div", { class: "row" }, h("button", { onclick: pickClass }, "Sınıfı değiştir")),
        );
        main.className = "wide";
        main.focus();
    }

    pickClass();
}

function passwordForm(onDone) {
    return h(
        "form",
        {
            class: "panel",
            onsubmit: (event) =>
                run(event, async () => {
                    const data = Object.fromEntries(new FormData(event.target));
                    if (data.new !== data.again) {
                        throw new Error("Yeni parolalar aynı değil.");
                    }
                    session = await api("POST", "password", data);
                    toast("Parolanız değişti.");
                    onDone();
                }),
        },
        input("current", "Şu anki parola", { type: "password", autocomplete: "current-password" }),
        input("new", "Yeni parola (en az 8 karakter)", {
            type: "password",
            autocomplete: "new-password",
            minlength: 8,
        }),
        input("again", "Yeni parola, yeniden", {
            type: "password",
            autocomplete: "new-password",
            minlength: 8,
        }),
        errorLine(),
        h("button", { class: "primary" }, "Parolayı değiştir"),
    );
}

function accountScreen() {
    if (isPicked()) {
        show("Hesabım", h("p", {}, `${session.user.full_name} olarak çalışıyorsun. Sen değilsen çıkış yap.`));
        return;
    }
    show(
        "Hesabım",
        h("p", {}, "Kullanıcı adınız: ", h("strong", {}, session.user.username)),
        session.user.external_login
            ? h("p", {}, `${session.external_login_name} parolanızla giriyorsunuz. Değiştirmek için ${session.external_login_name} ayarlarını kullanın.`)
            : passwordForm(route),
    );
}

function randomPassword() {
    // no look-alike characters, as it may be written on paper
    const alphabet = "abcdefghjkmnpqrstuvwxyz23456789";
    const limit = 256 - (256 % alphabet.length);
    let result = "";
    while (result.length < 10) {
        const [byte] = crypto.getRandomValues(new Uint8Array(1));
        if (byte < limit) {
            result += alphabet[byte % alphabet.length];
        }
    }
    return result;
}

const ROLES = [
    { id: "student", name: "Talebe" },
    { id: "teacher", name: "Öğretmen" },
    { id: "admin", name: "Yönetici" },
];

async function usersScreen(id) {
    const { users, classes } = await api("GET", "users");
    if (id !== screenId) {
        return;
    }
    const reload = () => usersScreen(screenId);
    const classNames = new Map(classes.map((c) => [c.id, c.name]));

    function temporaryPassword() {
        return [
            input("password", "Geçici parola", {
                value: randomPassword(),
                minlength: 8,
                autocomplete: "off",
            }),
            h("p", { class: "muted" }, "Parolayı kişiye iletin. İlk girişte değiştirmesi istenir."),
        ];
    }

    function roleFields(user) {
        const role = select(ROLES, { id: "f-role", name: "role" });
        role.value = user?.role ?? "student";
        return [
            h("label", { for: "f-role" }, "Görevi"),
            role,
            classes.length > 0
            && h(
                "fieldset",
                {},
                h("legend", {}, "Sınıfları"),
                classes.map((c) =>
                    h(
                        "label",
                        { class: "check" },
                        h("input", {
                            type: "checkbox",
                            name: "classes",
                            value: c.id,
                            checked: user?.classes.includes(c.id),
                        }),
                        c.name,
                    )
                ),
            ),
        ];
    }

    const roleData = (data) => ({ role: data.get("role"), classes: data.getAll("classes").map(Number) });

    function userRow(user) {
        const self = user.id === session.user.id;
        const details = [
            user.username,
            user.classes.map((c) => classNames.get(c)).join(", "),
            user.external_login
                ? `${session.external_login_name} parolasıyla girer`
                : session.student_picker && user.role === "student"
                ? "adını seçerek girer"
                : !user.has_password && "parolası yok",
        ].filter(Boolean);
        return h(
            "li",
            {},
            h(
                "div",
                { class: "text" },
                h("strong", {}, user.full_name),
                " ",
                user.role !== "student"
                    && h("span", { class: "tag" }, ROLES.find((r) => r.id === user.role).name),
                " ",
                !user.active && h("span", { class: "tag" }, "Kapalı"),
                h("div", { class: "muted" }, details.join(", ")),
            ),
            self && h("span", { class: "muted" }, "Siz"),
            h("button", {
                onclick: () =>
                    formDialog(`${user.full_name}: düzenle`, roleFields(user), "Kaydet", async (data) => {
                        await api("PATCH", `users/${user.id}`, roleData(data));
                        await reload();
                    }),
            }, "Düzenle"),
            !self && [
                !user.external_login && !(session.student_picker && user.role === "student") && h("button", {
                    onclick: () =>
                        formDialog(
                            `${user.full_name}: parola ${user.has_password ? "sıfırla" : "ver"}`,
                            temporaryPassword(),
                            user.has_password ? "Sıfırla" : "Ver",
                            async (data) => {
                                await api("POST", `users/${user.id}/password`, { password: data.get("password") });
                                toast("Geçici parola kaydedildi.");
                                await reload();
                            },
                        ),
                }, user.has_password ? "Parola sıfırla" : "Parola ver"),
                h("button", {
                    onclick: (event) =>
                        run(event, async () => {
                            await api("PATCH", `users/${user.id}`, { active: !user.active });
                            await reload();
                        }),
                }, user.active ? "Kapat" : "Aç"),
            ],
        );
    }

    show(
        "Kullanıcılar",
        h("p", { class: "muted" }, "Kapatılan hesabın kartları silinmez, hesap açılınca geri gelir."),
        h(
            "div",
            { class: "row" },
            h("button", {
                class: "primary",
                onclick: () =>
                    formDialog(
                        "Yeni kullanıcı",
                        [
                            input("full_name", "Adı soyadı", { autocomplete: "off", maxlength: 100 }),
                            input("username", "Kullanıcı adı", { autocomplete: "off", autocapitalize: "none" }),
                            temporaryPassword(),
                            roleFields(null),
                        ],
                        "Hesabı aç",
                        async (data) => {
                            await api("POST", "users", {
                                full_name: data.get("full_name"),
                                username: data.get("username"),
                                password: data.get("password"),
                                ...roleData(data),
                            });
                            toast("Hesap açıldı.");
                            await reload();
                        },
                    ),
            }, "Yeni kullanıcı"),
            h("button", {
                onclick: () =>
                    formDialog("Yeni sınıf", input("name", "Sınıf adı", { maxlength: 60 }), "Oluştur", async (data) => {
                        await api("POST", "classes", { name: data.get("name") });
                        await reload();
                    }),
            }, "Yeni sınıf"),
        ),
        h("ul", { class: "list panel" }, users.map(userRow)),
    );
}

/** The account was opened without a password, so nothing can be deleted from it. */
function isPicked() {
    return session.student_picker && session.user.role === "student";
}

/** Students only study the cards that they are given. The server enforces this. */
function canAdd() {
    return session.user.is_staff;
}

// Decks
////////////////////////////////////////////////////////////////////////////

async function undo(after) {
    const { undone } = await api("POST", "undo");
    toast(`Geri alındı: ${undone}`);
    await after();
}

async function decksScreen(id) {
    const data = await api("GET", "decks");
    if (id !== screenId) {
        return;
    }
    const reload = () => decksScreen(screenId);
    let color = 0;

    function deckItems(deck, parentPath) {
        const path = parentPath ? `${parentPath}::${deck.name}` : deck.name;
        const due = deck.new + deck.learn + deck.review;
        const status = due
            ? `${due} kart seni bekliyor`
            : deck.total
            ? "Bugünlük bitti"
            : "Henüz kart yok";

        const menu = h(
            "details",
            { class: "menu" },
            h("summary", { "aria-label": `${deck.name} seçenekleri` }, "Seçenekler"),
            h(
                "div",
                {},
                canAdd() && !deck.filtered && h("a", { href: `#/add/${deck.id}` }, "Kart ekle"),
                h("a", { href: `#/browse/${encodeURIComponent(`did:${deck.id}`)}` }, "Kartları gör"),
                !isPicked() && !deck.filtered && h("a", { href: `#/options/${deck.id}` }, "Çalışma ayarları"),
                !isPicked() && h("button", {
                    onclick: () =>
                        formDialog(
                            "Desteyi yeniden adlandır",
                            input("name", "Deste adı", { value: path }),
                            "Kaydet",
                            async (form) => {
                                await api("PATCH", `decks/${deck.id}`, { name: form.get("name") });
                                await reload();
                            },
                        ),
                }, "Yeniden adlandır"),
                h("a", { href: `/api/decks/${deck.id}/export`, download: true }, "Dışa aktar"),
                h(
                    "a",
                    { href: `/api/decks/${deck.id}/export?scheduling=1`, download: true },
                    "Çalışma geçmişiyle aktar",
                ),
                !isPicked() && h("button", {
                    class: "danger",
                    onclick: () =>
                        formDialog(
                            "Desteyi sil",
                            h("p", {}, `"${path}" destesi ve içindeki ${deck.total} kart silinsin mi?`),
                            "Sil",
                            async () => {
                                await api("DELETE", `decks/${deck.id}`);
                                toast("Deste silindi. Geri Al ile döndürebilirsiniz.");
                                await reload();
                            },
                            true,
                        ),
                }, "Sil"),
            ),
        );

        const index = color++ % PIPS.length;
        const items = [
            h(
                "li",
                {},
                h(
                    "div",
                    { class: `deck c${index}` },
                    h(
                        "a",
                        { href: `#/study/${deck.id}` },
                        pip(index),
                        h("strong", {}, deck.name),
                        h("span", {}, status),
                        pip(index),
                    ),
                    h(
                        "div",
                        { class: "under" },
                        deck.children.length > 0
                            ? h("button", {
                                "aria-expanded": String(!deck.collapsed),
                                onclick: (event) =>
                                    run(event, async () => {
                                        await api("PATCH", `decks/${deck.id}`, { collapsed: !deck.collapsed });
                                        await reload();
                                    }),
                            }, `${deck.children.length} alt deste`)
                            : h("span"),
                        menu,
                    ),
                ),
            ),
        ];
        if (!deck.collapsed && deck.children.length > 0) {
            items.push(
                h(
                    "li",
                    { class: "tray" },
                    h("h2", {}, deck.name),
                    h("ul", { class: "decks" }, deck.children.flatMap((child) => deckItems(child, path))),
                ),
            );
        }
        return items;
    }

    show(
        "Destelerim",
        h("ul", { class: "decks" }, data.decks.flatMap((deck) => deckItems(deck, ""))),
        h(
            "div",
            { class: "row" },
            canAdd() && h("button", {
                class: "primary",
                onclick: () =>
                    formDialog(
                        "Yeni deste",
                        input("name", "Deste adı"),
                        "Oluştur",
                        async (form) => {
                            await api("POST", "decks", { name: form.get("name") });
                            await reload();
                        },
                    ),
            }, "Yeni deste"),
            canAdd() && h("button", { onclick: () => (location.hash = "#/import") }, "Dosyadan yükle"),
            data.undo
                && h("button", { onclick: (event) => run(event, () => undo(reload)) }, `Geri al: ${data.undo}`),
        ),
        h("p", { class: "muted" }, data.studied_today),
    );
    main.className = "wide";
}

// Studying
////////////////////////////////////////////////////////////////////////////

function duration(secs) {
    const minutes = Math.max(1, Math.ceil(secs / 60));
    return minutes < 60 ? `${minutes} dakika` : `${Math.ceil(minutes / 60)} saat`;
}

async function studyScreen(id, deckId) {
    // the link that gives the frame access to media expires
    await loadSession();
    if (id !== screenId) {
        return;
    }

    let state = null;
    // null until the card has been turned over
    let answer = null;
    let side = "question";
    let shownAt = 0;
    let doneCount = 0;
    let busy = false;
    let shown = () => {};

    const title = h("h1", {}, "");
    const counts = h("p", { class: "counts" });
    const progress = h("div", { class: "progress" }, h("div"));
    const frame = h("iframe", {
        title: "Kart",
        // Never add allow-same-origin: cards may contain JS from shared decks.
        sandbox: "allow-scripts allow-popups allow-popups-to-escape-sandbox",
        allow: "autoplay *",
        src: `/card/${session.card_token}/`,
    });
    const flashcard = h("div", { class: "flashcard" }, frame);
    const stage = h("div", { class: "stage" }, flashcard);
    const answers = h("div", { class: "answers" });
    const undoButton = h("button", {
        onclick: () =>
            guard(async () => {
                const { undone } = await api("POST", "undo");
                toast(`Geri alındı: ${undone}`);
                doneCount = Math.max(0, doneCount - 1);
                await update(await api("POST", "study/next", { deck_id: deckId }));
            }),
    }, "Geri al");
    const more = h(
        "details",
        { class: "menu" },
        h("summary", {}, "Kart"),
        h(
            "div",
            {},
            canAdd() && h("button", { onclick: () => (location.hash = `#/edit/${state.card.note_id}`) }, "Düzenle"),
            h("button", { onclick: () => post({ type: "replay" }) }, "Sesi yeniden çal"),
            h("button", { onclick: () => cardAction("bury") }, "Yarına ertele"),
            h("button", { onclick: () => cardAction("suspend") }, "Askıya al"),
            h("button", { onclick: () => (location.hash = `#/info/${state.card.id}`) }, "Kart bilgisi"),
        ),
    );

    document.title = `Çalışma - ${session.app_name}`;
    main.className = "study";
    main.replaceChildren(
        h("div", { class: "study-head" }, title, undoButton, more),
        progress,
        counts,
        stage,
        answers,
    );

    function post(message) {
        // the frame's origin is opaque, so it can't be named here
        frame.contentWindow.postMessage(message, "*");
    }

    /** Draws a side of the card, and waits until its images and math are ready. */
    function draw(nextSide, content, autoplay) {
        side = nextSide;
        flashcard.classList.toggle("back", side === "answer");
        const done = new Promise((resolve) => (shown = resolve));
        post({ type: "show", side, ...content, autoplay });
        return Promise.race([done, new Promise((resolve) => setTimeout(resolve, 1500))]);
    }

    function animate(from, to, duration, easing) {
        if (matchMedia("(prefers-reduced-motion: reduce)").matches) {
            return Promise.resolve();
        }
        return flashcard.animate([{ transform: from }, { transform: to }], {
            duration,
            easing,
            fill: "forwards",
        }).finished;
    }

    /** Turns the card over; the other side is drawn while the card is edge-on. */
    async function turn(drawOther, direction) {
        const start = getComputedStyle(flashcard).transform;
        await animate(
            start === "none" ? "rotateY(0deg)" : start,
            `rotateY(${90 * direction}deg)`,
            170,
            "ease-in",
        );
        try {
            await drawOther();
        } finally {
            await animate(
                `rotateY(${-90 * direction}deg)`,
                "rotateY(0deg)",
                300,
                "cubic-bezier(.3, 1.4, .5, 1)",
            );
            flashcard.getAnimations().forEach((animation) => animation.cancel());
        }
    }

    async function guard(action) {
        if (busy) {
            return;
        }
        busy = true;
        try {
            await action();
        } catch (error) {
            toast(error.message);
            if (error.code === "stale_card" && id === screenId) {
                await update(await api("POST", "study/next", { deck_id: deckId }));
            }
        } finally {
            busy = false;
        }
    }

    function cardAction(action) {
        more.open = false;
        guard(async () => {
            await api("POST", "cards/action", { card_id: state.card.id, action });
            await update(await api("POST", "study/next", { deck_id: deckId }));
        });
    }

    async function update(next) {
        if (id !== screenId) {
            return;
        }
        state = next;
        answer = null;
        title.textContent = state.deck;
        undoButton.hidden = !state.counts.undo;
        const queue = state.card?.queue;
        const left = state.counts.new + state.counts.learn + state.counts.review;
        progress.firstChild.style.setProperty("--done", doneCount / Math.max(1, doneCount + left));
        counts.replaceChildren(
            ...[["new", "new", "Yeni"], ["learning", "learn", "Öğreniliyor"], ["review", "review", "Tekrar"]]
                .map(([name, key, label]) =>
                    h("span", { class: queue === name && "on" }, `${label}: ${state.counts[key]}`)
                ),
        );
        main.querySelector(".done")?.remove();
        more.hidden = stage.hidden = answers.hidden = counts.hidden = !state.card;
        if (!state.card) {
            post({ type: "show", side: "question", html: "", body_class: "", audio: [] });
            main.append(finished(state));
            return;
        }
        answers.replaceChildren(
            h("button", { class: "wide", onclick: () => post({ type: "collect" }) }, "Kartı çevir"),
        );
        await draw("question", state.card.question, state.card.question.autoplay);
        shownAt = Date.now();
        animate("translate(10px, 10px)", "none", 180, "ease-out");
    }

    function finished({ finished: info }) {
        const lines = [];
        if (info.next_learn_secs) {
            lines.push(`Sıradaki kart ${duration(info.next_learn_secs)} sonra hazır olacak.`);
        }
        if (info.new_remaining || info.review_remaining) {
            lines.push("Bugünkü kart sınırına ulaştın. Yarın devam edebilirsin.");
        }
        return h(
            "div",
            { class: "panel done" },
            h("div", { class: "fan", "aria-hidden": "true" }, [1, 0, 2].map((i) => h("span", { class: `c${i}` }, pip(i)))),
            h("h2", {}, doneCount ? `Aferin! ${doneCount} kart çalıştın.` : "Bu destede şimdi çalışılacak kart yok."),
            lines.map((line) => h("p", {}, line)),
            h(
                "div",
                { class: "row" },
                h("button", { class: "primary", onclick: () => (location.hash = "#/") }, "Destelere dön"),
                canAdd() && h("button", { onclick: () => (location.hash = `#/add/${deckId}`) }, "Kart ekle"),
            ),
        );
    }

    function showRatings() {
        answers.replaceChildren(
            // colors: red, yellow, green, blue
            ...[["Yine", 1], ["Zor", 0], ["İyi", 4], ["Kolay", 2]].map(([label, color], index) =>
                h(
                    "button",
                    { class: `c${color}`, onclick: () => rate(index + 1) },
                    label,
                    h("small", {}, state.card.intervals[index]),
                )
            ),
        );
        answers.children[2].focus({ preventScroll: true });
    }

    function flip(typed, direction = 1) {
        if (!state?.card) {
            return;
        }
        guard(async () => {
            const { card } = state;
            if (answer) {
                // the answer has been seen; look at either side again
                const back = side === "answer";
                await turn(
                    () => draw(back ? "question" : "answer", back ? card.question : answer, false),
                    direction,
                );
                return;
            }
            const request = api("POST", "study/reveal", { card_id: card.id, typed });
            // handled below, once the card is edge-on
            request.catch(() => {});
            await turn(async () => {
                const result = await request;
                await draw("answer", result, result.autoplay);
                answer = result;
            }, direction);
            if (id === screenId) {
                showRatings();
            }
        });
    }

    function rate(rating) {
        if (!answer) {
            return;
        }
        guard(async () => {
            const next = await api("POST", "study/answer", {
                deck_id: deckId,
                card_id: state.card.id,
                rating,
                millis: Date.now() - shownAt,
            });
            doneCount++;
            await animate("none", "translateX(120%) rotate(12deg)", 200, "ease-in");
            flashcard.getAnimations().forEach((animation) => animation.cancel());
            await update(next);
        });
    }

    function onKey(key) {
        if (!state?.card) {
            return;
        }
        if (key === "r") {
            post({ type: "replay" });
        } else if (key === "f") {
            post({ type: "collect" });
        } else if (!answer) {
            if (key === " " || key === "Enter") {
                post({ type: "collect" });
            }
        } else if (key === " " || key === "Enter") {
            rate(3);
        } else if ("1234".includes(key)) {
            rate(Number(key));
        }
    }

    function onKeyDown(event) {
        const inControl = event.target.closest("a, button, input, textarea, select, summary, dialog");
        const activates = event.key === " " || event.key === "Enter";
        if (
            event.ctrlKey || event.metaKey || event.altKey || event.repeat
            || (inControl && activates) || event.target.closest("input, textarea, select, dialog")
        ) {
            return;
        }
        if ([" ", "Enter", "1", "2", "3", "4", "r", "f"].includes(event.key)) {
            event.preventDefault();
            onKey(event.key);
        }
    }

    let ready;
    const frameReady = new Promise((resolve) => (ready = resolve));

    // What a card can send is limited to what its user could do with a key press.
    function onMessage(event) {
        if (event.source !== frame.contentWindow || typeof event.data !== "object" || !event.data) {
            return;
        }
        const { type } = event.data;
        if (type === "ready") {
            ready();
        } else if (type === "shown") {
            shown();
        } else if (type === "flip") {
            flip(String(event.data.typed), event.data.direction < 0 ? -1 : 1);
        } else if (type === "key" && typeof event.data.key === "string") {
            onKey(event.data.key);
        } else if (type === "drag" && Number.isFinite(event.data.x)) {
            const { x } = event.data;
            flashcard.style.setProperty("--x", `${Math.max(-64, Math.min(64, x * 0.48))}px`);
            flashcard.style.setProperty("--angle", `${Math.max(-12, Math.min(12, x / 18))}deg`);
        }
    }

    window.addEventListener("message", onMessage);
    document.addEventListener("keydown", onKeyDown);
    cleanup = () => {
        window.removeEventListener("message", onMessage);
        document.removeEventListener("keydown", onKeyDown);
    };

    const [first] = await Promise.all([api("POST", "study/next", { deck_id: deckId }), frameReady]);
    await update(first);
}

// Notes
////////////////////////////////////////////////////////////////////////////

function splitTags(text) {
    return text.split(/\s+/).filter(Boolean);
}

async function addScreen(id, deckId) {
    const [data] = await Promise.all([api("GET", "notetypes"), loadSession()]);
    if (id !== screenId) {
        return;
    }
    const decks = select(data.decks, { id: "deck" });
    const types = select(data.notetypes, { id: "notetype", onchange: () => draw() });
    decks.value = data.decks.some((d) => d.id === deckId) ? deckId : data.default_deck;
    types.value = data.default_notetype;
    const tags = h("input", { id: "tags", autocapitalize: "none" });
    const holder = h("div");
    let editor;

    function draw() {
        const notetype = data.notetypes.find((nt) => nt.id === types.value);
        const old = editor?.values() ?? [];
        editor = createEditor(
            notetype.fields.map((name, index) => ({ name, value: old[index] ?? "" })),
            session.card_token,
            notetype.cloze,
        );
        holder.replaceChildren(editor.element);
    }

    show(
        "Kart ekle",
        h(
            "form",
            {
                class: "panel",
                onsubmit: (event) =>
                    run(event, async () => {
                        const result = await api("POST", "notes", {
                            notetype_id: types.value,
                            deck_id: decks.value,
                            fields: editor.values(),
                            tags: splitTags(tags.value),
                        });
                        event.target?.querySelector?.(".error")?.replaceChildren();
                        toast(
                            result.duplicate
                                ? "Eklendi. Aynı ilk alana sahip başka bir not da var."
                                : `${result.cards} kart eklendi.`,
                        );
                        editor = null;
                        draw();
                        editor.focus();
                    }),
            },
            h("label", { for: "deck" }, "Deste"),
            decks,
            h("label", { for: "notetype" }, "Not türü"),
            types,
            holder,
            h("label", { for: "tags" }, "Etiketler (boşlukla ayırın)"),
            tags,
            errorLine(),
            h("button", { class: "primary" }, "Ekle"),
        ),
    );
    draw();
    editor.focus();
}

async function editScreen(id, noteId) {
    const [note] = await Promise.all([api("GET", `notes/${noteId}`), loadSession()]);
    if (id !== screenId) {
        return;
    }
    const isCloze = note.fields.some((f) => /\{\{c\d+::/.test(f.value));
    const editor = createEditor(note.fields, session.card_token, isCloze);
    const tags = h("input", { id: "tags", value: note.tags.join(" "), autocapitalize: "none" });
    show(
        "Notu düzenle",
        h("p", { class: "muted" }, `Not türü: ${note.notetype}`),
        h(
            "form",
            {
                class: "panel",
                onsubmit: (event) =>
                    run(event, async () => {
                        await api("PUT", `notes/${noteId}`, {
                            fields: editor.values(),
                            tags: splitTags(tags.value),
                        });
                        toast("Kaydedildi.");
                        history.back();
                    }),
            },
            editor.element,
            h("label", { for: "tags" }, "Etiketler (boşlukla ayırın)"),
            tags,
            errorLine(),
            h(
                "div",
                { class: "row" },
                h("button", { class: "primary" }, "Kaydet"),
                h("button", { type: "button", onclick: () => history.back() }, "Vazgeç"),
            ),
        ),
    );
}

async function browseScreen(id, query = "") {
    let offset = 0;
    const search = h("input", {
        type: "search",
        name: "q",
        value: query,
        "aria-label": "Kartlarda ara",
        placeholder: "Aranacak metin",
    });
    const results = h("div");

    async function load() {
        const data = await api("GET", `cards?q=${encodeURIComponent(query)}&offset=${offset}`);
        if (id !== screenId) {
            return;
        }
        if (offset >= data.total && offset > 0) {
            offset -= data.page_size;
            return load();
        }
        const act = (action) => (event) =>
            run(event, async () => {
                await action();
                await load();
            });
        const row = (card) =>
            h(
                "li",
                {},
                h(
                    "div",
                    { class: "text" },
                    h("strong", {}, card.text || "(yalnızca görsel veya ses)"),
                    h("div", {}, card.back),
                    h("div", { class: "muted" }, `${card.deck} / ${card.template}`),
                ),
                card.suspended && h("span", { class: "tag" }, "Askıda"),
                canAdd() && h("button", { onclick: () => (location.hash = `#/edit/${card.note_id}`) }, "Düzenle"),
                h("button", {
                    onclick: act(() =>
                        api("POST", "cards/action", {
                            card_id: card.id,
                            action: card.suspended ? "unsuspend" : "suspend",
                        })
                    ),
                }, card.suspended ? "Askıdan al" : "Askıya al"),
                h("button", { onclick: () => (location.hash = `#/info/${card.id}`) }, "Bilgi"),
                !isPicked() && h("button", {
                    class: "danger",
                    onclick: () =>
                        formDialog(
                            "Notu sil",
                            h("p", {}, `"${card.text}" notu ve bütün kartları silinsin mi?`),
                            "Sil",
                            async () => {
                                await api("DELETE", `notes/${card.note_id}`);
                                toast("Not silindi. Destelerim sayfasından geri alabilirsiniz.");
                                await load();
                            },
                            true,
                        ),
                }, "Sil"),
            );
        const move = (step) => (event) =>
            run(event, async () => {
                offset += step;
                await load();
                main.scrollIntoView();
            });
        results.replaceChildren(
            h("p", { class: "muted", role: "status" }, `${data.total} kart`),
            data.cards.length > 0 && h("ul", { class: "list panel" }, data.cards.map(row)),
            h(
                "div",
                { class: "row" },
                offset > 0 && h("button", { onclick: move(-data.page_size) }, "Önceki"),
                offset + data.page_size < data.total
                    && h("button", { onclick: move(data.page_size) }, "Sonraki"),
            ),
        );
        // replaceChildren() renders false as text
        for (const node of [...results.childNodes]) {
            if (node.nodeType === Node.TEXT_NODE) {
                node.remove();
            }
        }
    }

    show(
        "Kartlar",
        h(
            "form",
            {
                class: "row",
                role: "search",
                onsubmit: (event) =>
                    run(event, async () => {
                        query = search.value;
                        offset = 0;
                        history.replaceState(null, "", `#/browse/${encodeURIComponent(query)}`);
                        await load();
                    }),
            },
            h("div", { class: "grow" }, search),
            h("button", { class: "primary" }, "Ara"),
        ),
        h("p", { class: "muted" }, "Anki arama kuralları geçerlidir. Örnek: deck:Matematik, tag:zor, is:due"),
        results,
    );
    main.className = "wide";
    await load();
}

// Files, and Anki's own pages
////////////////////////////////////////////////////////////////////////////

async function importScreen(id) {
    const { decks, default_deck } = await api("GET", "notetypes");
    if (id !== screenId) {
        return;
    }
    const file = h("input", { id: "file", name: "file", type: "file", required: true, accept: ".apkg,.csv,.tsv,.txt" });
    const deck = select(decks, { id: "deck_id", name: "deck_id" });
    deck.value = default_deck;
    const result = h("p", { role: "status" });
    const forText = h("div", { class: "stack", hidden: true }, h("label", { for: "deck_id" }, "Eklenecek deste"), deck);
    const forPackage = h(
        "label",
        { class: "check", hidden: true },
        h("input", { type: "checkbox", name: "scheduling", value: "1" }),
        "Dosyadaki çalışma geçmişini de al",
    );
    file.addEventListener("change", () => {
        const isPackage = /\.apkg$/i.test(file.value);
        forPackage.hidden = !file.value || !isPackage;
        forText.hidden = !file.value || isPackage;
    });
    show(
        "Dosyadan yükle",
        h("p", {}, "Anki destesi (.apkg) ya da tablo ve metin dosyası (.csv, .tsv, .txt) yükleyebilirsiniz."),
        h(
            "form",
            {
                class: "panel",
                onsubmit: (event) => {
                    const data = new FormData(event.target);
                    result.textContent = "";
                    run(event, async () => {
                        result.textContent = "Yükleniyor...";
                        try {
                            const log = await api("POST", "import", data);
                            result.textContent =
                                `${log.new} not eklendi, ${log.updated} not güncellendi, ${log.duplicate} not zaten vardı`
                                + (log.failed ? `, ${log.failed} not alınamadı.` : ".");
                            file.value = "";
                        } catch (error) {
                            result.textContent = "";
                            throw error;
                        }
                    });
                },
            },
            h("label", { for: "file" }, "Dosya"),
            file,
            forPackage,
            forText,
            errorLine(),
            h("button", { class: "primary" }, "Yükle"),
            result,
        ),
    );
}

/** Shows one of the pages that Anki's desktop version uses. */
function ankiPage(title, path, onSaved) {
    const frame = h("iframe", {
        class: "page-frame",
        title,
        src: path,
        onload: () => {
            const page = frame.contentWindow;
            // the desktop app sets the font from outside
            page.document.body.style.fontFamily = "system-ui, sans-serif";
            page.bridgeCommand = (command) => {
                if (command.startsWith("browserSearch:")) {
                    location.hash = `#/browse/${encodeURIComponent(command.slice(14).trim())}`;
                }
            };
            // the page relies on the desktop app to close it after saving
            const original = page.fetch;
            page.fetch = async (...args) => {
                const response = await original.apply(page, args);
                if (response.ok && String(args[0]).endsWith("/updateDeckConfigs")) {
                    onSaved?.();
                }
                return response;
            };
        },
    });
    show(title, frame);
    main.className = "wide";
}

// Navigation
////////////////////////////////////////////////////////////////////////////

const STAFF_SCREENS = ["add", "edit", "import", "classes", "class"];
const screens = {
    "": decksScreen,
    study: studyScreen,
    add: addScreen,
    edit: editScreen,
    browse: browseScreen,
    import: importScreen,
    stats: () => ankiPage("İstatistikler", "/graphs"),
    options: (_id, deckId) =>
        ankiPage("Çalışma ayarları", `/deck-options/${deckId}`, () => {
            toast("Ayarlar kaydedildi.");
            location.hash = "#/";
        }),
    info: (_id, cardId) => ankiPage("Kart bilgisi", `/card-info/${cardId}`),
    classes: classesScreen,
    class: classScreen,
    account: accountScreen,
    users: usersScreen,
};

function drawFrame(current) {
    const top = document.getElementById("top");
    const { user } = session;
    top.hidden = !user || user.must_change_password;
    const link = (name, label) =>
        h("a", {
            href: `#/${name}`,
            "aria-current": current === name || (current === "class" && name === "classes") ? "page" : null,
        }, label);
    if (!top.hidden) {
        top.replaceChildren(
            h(
                "nav",
                { "aria-label": "Ana menü" },
                user.is_staff && link("classes", "Sınıflar"),
                link("", "Desteler"),
                canAdd() && link("add", "Kart ekle"),
                link("browse", "Kartlar"),
                link("stats", "İstatistikler"),
                h(
                    "div",
                    { class: "right" },
                    user.is_admin ? link("users", "Kullanıcılar") : "",
                    link("account", user.full_name),
                    h("button", {
                        onclick: (event) =>
                            run(event, async () => {
                                await api("POST", "logout");
                                await loadSession();
                                location.hash = "#/";
                                route();
                            }),
                    }, "Çıkış"),
                ),
            ),
        );
    }
    document.getElementById("foot").replaceChildren(
        "Anki tabanlı özgür yazılım (AGPL-3.0). ",
        h("a", { href: session.source_url, rel: "noreferrer" }, "Kaynak kodu"),
    );
}

async function route() {
    const id = ++screenId;
    cleanup?.();
    cleanup = null;
    document.querySelectorAll("dialog").forEach((dialog) => dialog.close());
    const [name, ...rest] = location.hash.replace(/^#\/?/, "").split("/");
    const { user } = session;
    drawFrame(name);
    if (!user) {
        try {
            await loginScreen(id);
        } catch (error) {
            show("Giriş açılamadı", h("p", {}, error.message));
        }
        return;
    }
    if (user.must_change_password) {
        show(
            "Yeni parola belirleyin",
            h("p", {}, "Geçici parolayla girdiniz. Devam etmek için kendi parolanızı belirleyin."),
            passwordForm(route),
        );
        return;
    }
    if (STAFF_SCREENS.includes(name) && !user.is_staff) {
        location.replace("#/");
        return;
    }
    const screen = Object.hasOwn(screens, name) ? screens[name] : decksScreen;
    try {
        await screen(id, ...(rest.length ? [decodeURIComponent(rest.join("/"))] : []));
    } catch (error) {
        if (id === screenId) {
            show("Sayfa açılamadı", h("p", { class: "error" }, error.message));
        }
    }
}

// close open menus when clicking elsewhere
document.addEventListener("click", (event) => {
    for (const menu of document.querySelectorAll("details.menu[open]")) {
        if (!menu.contains(event.target) || event.target.closest(".menu > div")) {
            menu.open = false;
        }
    }
});

window.addEventListener("hashchange", () => {
    // the skip link also changes the hash
    if (location.hash === "#main") {
        return;
    }
    route();
    scrollTo(0, 0);
});

try {
    await loadSession();
    route();
} catch (error) {
    main.append(h("p", { class: "error" }, error.message));
}
