/* Copyright: Anki Software, LLC and contributors
License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html */

/* The screens of teachers: handing out decks, and seeing who studied how much. */

import { api, formDialog, h, input, isCurrent, run, show, studentPicker, toast } from "./app.js";

const PERIODS = [["1", "Bugün"], ["7", "Son 7 gün"], ["30", "Son 30 gün"], ["0", "Tümü"]];
const DAY = 86400000;
const collator = new Intl.Collator("tr");
const number = (value) => value.toLocaleString("tr-TR");

const main = document.getElementById("main");
let period = "7";
let sort = { key: "name", down: false };

function daysAgoLabel(daysAgo, options = { day: "numeric", month: "long" }) {
    return new Date(Date.now() - daysAgo * DAY).toLocaleDateString("tr-TR", options);
}

function lastStudied(student) {
    if (!student.last_studied) {
        return "Hiç";
    }
    const daysAgo = student.history.length - 1 - student.history.findLastIndex((n) => n > 0);
    if (daysAgo === 0) {
        return "Bugün";
    }
    if (daysAgo === 1) {
        return "Dün";
    }
    return new Date(student.last_studied * 1000).toLocaleDateString("tr-TR", { day: "numeric", month: "short" });
}

/** One bar per day. The numbers are also given as text, for those who can't see or hover. */
function dayChart(history, title) {
    const max = Math.max(...history, 1);
    const last = history.length - 1;
    const tip = h("p", { class: "chart-tip", "aria-hidden": "true" });
    const describe = (index) => `${daysAgoLabel(last - index)}: ${number(history[index])} kart`;
    const rest = () => (tip.textContent = `En yoğun gün ${number(Math.max(...history))} kart`);
    rest();
    return h(
        "figure",
        { class: "chart" },
        h("figcaption", {}, title),
        tip,
        h(
            "ol",
            { onpointerleave: rest },
            history.map((count, index) =>
                h(
                    "li",
                    {
                        onpointerenter: () => (tip.textContent = describe(index)),
                        onclick: () => (tip.textContent = describe(index)),
                    },
                    h("span", { class: "sr" }, describe(index)),
                    h("i", { style: `height: ${(100 * count) / max}%`, class: count ? null : "none" }),
                )
            ),
        ),
        h(
            "div",
            { class: "chart-ends", "aria-hidden": "true" },
            h("span", {}, daysAgoLabel(last, { day: "numeric", month: "short" })),
            h("span", {}, "Bugün"),
        ),
    );
}

export async function classesScreen(id) {
    const { classes } = await api("GET", "classes");
    if (!isCurrent(id)) {
        return;
    }
    show(
        "Sınıflar",
        classes.length === 0
            ? h("p", {}, "Size bağlı sınıf yok. Yöneticinizden sizi bir sınıfa eklemesini isteyin.")
            : h(
                "ul",
                { class: "decks" },
                classes.map((c, index) =>
                    h(
                        "li",
                        {},
                        h(
                            "div",
                            { class: `deck short c${index % 5}` },
                            h(
                                "a",
                                { href: `#/class/${c.id}` },
                                h("strong", {}, c.name),
                                h("span", {}, `${c.students} talebe, ${c.packages} deste`),
                            ),
                        ),
                    )
                ),
            ),
        classes.length > 0
            && h(
                "div",
                { class: "row" },
                h("button", { class: "primary", onclick: () => packageDialog(classes, [], () => classesScreen(id)) }, "Deste dağıt"),
            ),
    );
    main.className = "wide";
}

function packageDialog(classes, chosen, after) {
    formDialog(
        "Deste dağıt",
        [
            h("label", { for: "f-file" }, "Anki destesi (.apkg)"),
            h("input", { id: "f-file", name: "file", type: "file", required: true, accept: ".apkg" }),
            input("title", "Görünecek ad (boşsa destenin adı)", { required: false, maxlength: 100 }),
            h(
                "fieldset",
                {},
                h("legend", {}, "Hangi sınıflara?"),
                classes.map((c) =>
                    h(
                        "label",
                        { class: "check" },
                        h("input", { type: "checkbox", name: "class_id", value: c.id, checked: chosen.includes(c.id) }),
                        c.name,
                    )
                ),
            ),
            h("p", { class: "muted" }, "Kartlar sınıftaki herkese eklenir. Sınıfa sonradan gelenler de alır."),
        ],
        "Dağıt",
        async (data) => {
            const { cards } = await api("POST", "packages", data);
            toast(`${number(cards)} kartlık deste dağıtılıyor.`);
            await after();
        },
    );
}

function table(students, onOpen, redraw) {
    const columns = [
        ["name", "Talebe"],
        ["reviews", "Kart"],
        ["minutes", "Dakika"],
        ["active_days", "Gün"],
        ["recall", "Hatırlama"],
        ["last_studied", "Son çalışma"],
    ];
    const sorted = [...students].sort((a, b) => {
        const order = sort.key === "name"
            ? collator.compare(a.name, b.name)
            : (a[sort.key] ?? -1) - (b[sort.key] ?? -1) || collator.compare(b.name, a.name);
        return sort.down ? -order : order;
    });
    return h(
        "div",
        { class: "scroll", tabindex: 0, role: "region", "aria-label": "Talebe tablosu" },
        h(
            "table",
            {},
            h(
                "thead",
                {},
                h(
                    "tr",
                    {},
                    columns.map(([key, label]) =>
                        h(
                            "th",
                            {
                                scope: "col",
                                "aria-sort": sort.key === key ? (sort.down ? "descending" : "ascending") : null,
                            },
                            h("button", {
                                onclick: () => {
                                    // numbers are most useful with the highest first
                                    sort = { key, down: sort.key === key ? !sort.down : key !== "name" };
                                    redraw();
                                },
                            }, label),
                        )
                    ),
                ),
            ),
            h(
                "tbody",
                {},
                sorted.map((s) =>
                    h(
                        "tr",
                        {},
                        h("th", { scope: "row" }, h("button", { class: "name", onclick: () => onOpen(s) }, s.name)),
                        h("td", {}, number(s.reviews)),
                        h("td", {}, number(s.minutes)),
                        h("td", {}, s.active_days),
                        h("td", {}, s.recall === null ? "Veri yok" : `%${s.recall}`),
                        h("td", {}, lastStudied(s)),
                    )
                ),
            ),
        ),
    );
}

function studentDialog(student, packages) {
    const dialog = h(
        "dialog",
        { "aria-label": student.name },
        h("h2", {}, student.name),
        !studentPicker() && h("p", {}, `Kullanıcı adı: ${student.username}`),
        dayChart(student.history, "Son 14 günde çalıştığı kartlar"),
        h("h3", {}, "Sınıf desteleri"),
        packages.length === 0
            ? h("p", { class: "muted" }, "Bu sınıfa henüz deste dağıtılmadı.")
            : h(
                "ul",
                { class: "list" },
                packages.map((p) => {
                    const own = student.packages[p.id];
                    return h(
                        "li",
                        {},
                        h(
                            "div",
                            { class: "text" },
                            h("strong", {}, p.title),
                            h(
                                "div",
                                {},
                                own?.total
                                    ? `${own.total} kartın ${own.seen} tanesini gördü, ${own.mature} tanesini iyi biliyor.`
                                    : "Henüz almadı ya da kartları sildi.",
                            ),
                        ),
                    );
                }),
            ),
        h(
            "div",
            { class: "row" },
            !studentPicker() && h("button", { onclick: () => resetDialog(student) }, "Parola sıfırla"),
            h("button", { onclick: () => dialog.close() }, "Kapat"),
        ),
    );
    dialog.addEventListener("close", () => dialog.remove());
    document.body.append(dialog);
    dialog.showModal();
}

function resetDialog(student) {
    formDialog(
        `${student.name}: parola sıfırla`,
        [
            input("password", "Geçici parola (en az 8 karakter)", { minlength: 8, autocomplete: "off" }),
            h("p", { class: "muted" }, "İlk girişte kendi parolasını belirlemesi istenir."),
        ],
        "Sıfırla",
        async (data) => {
            await api("POST", `users/${student.id}/password`, { password: data.get("password") });
            toast("Parola sıfırlandı.");
        },
    );
}

function csvCell(value) {
    let text = String(value ?? "");
    // stop spreadsheets from running text as a formula
    if (/^[=+\-@\t\r]/.test(text)) {
        text = `'${text}`;
    }
    return `"${text.replaceAll("\"", "\"\"")}"`;
}

function downloadTable(name, students) {
    const rows = [
        ["Talebe", "Kart", "Dakika", "Gün", "Hatırlama yüzdesi", "Son çalışma"],
        ...students.map((s) => [
            s.name,
            s.reviews,
            s.minutes,
            s.active_days,
            s.recall,
            s.last_studied ? new Date(s.last_studied * 1000).toLocaleDateString("tr-TR") : "",
        ]),
    ];
    // Turkish Excel expects semicolons, and needs the mark to detect UTF-8
    const text = "\ufeff" + rows.map((row) => row.map(csvCell).join(";")).join("\r\n");
    const url = URL.createObjectURL(new Blob([text], { type: "text/csv" }));
    const periodName = PERIODS.find(([value]) => value === period)[1];
    h("a", { href: url, download: `${name} - ${periodName}.csv` }).click();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
}

function loginCards(classId, waiting) {
    formDialog(
        "Giriş kartları",
        h(
            "p",
            {},
            `${waiting} talebenin henüz parolası yok. Her birine geçici parola verilir ve kesip dağıtacağınız`
                + " kartlar açılır. Parolalar yalnız bir kez gösterilir.",
        ),
        "Kartları hazırla",
        async () => {
            const { class_name, cards } = await api("POST", `classes/${classId}/login-cards`);
            show(
                `${class_name} giriş kartları`,
                h(
                    "div",
                    { class: "row no-print" },
                    h("button", { class: "primary", onclick: () => print() }, "Yazdır"),
                    h("button", { onclick: () => classScreen(null, classId) }, "Sınıfa dön"),
                ),
                h("p", { class: "no-print" }, "Bu sayfadan çıkınca parolalar bir daha gösterilmez."),
                h(
                    "ul",
                    { class: "login-cards" },
                    cards.map((c) =>
                        h(
                            "li",
                            {},
                            h("strong", {}, c.name),
                            h("span", {}, "Adres: ", h("b", {}, location.host)),
                            h("span", {}, "Kullanıcı adı: ", h("b", {}, c.username)),
                            h("span", {}, "Geçici parola: ", h("b", {}, c.password)),
                        )
                    ),
                ),
            );
            main.className = "wide";
        },
    );
}

export async function classScreen(id, classId) {
    const [data, { classes }] = await Promise.all([
        api("GET", `classes/${classId}?days=${period}`),
        api("GET", "classes"),
    ]);
    // null after an action on this screen
    if (id !== null && !isCurrent(id)) {
        return;
    }
    const reload = () => classScreen(null, classId);
    const { students, packages, hardest } = data;
    const active = students.filter((s) => s.reviews > 0);
    const waiting = students.filter((s) => !s.has_password).length;
    const total = (key) => number(students.reduce((sum, s) => sum + s[key], 0));
    const history = students.length ? students[0].history.map((_, i) => students.reduce((n, s) => n + s.history[i], 0)) : [];
    const place = h("div");
    const redraw = () => {
        const focused = place.querySelector("th[scope=col] button:focus")?.textContent;
        place.replaceChildren(table(students, (s) => studentDialog(s, packages), redraw));
        [...place.querySelectorAll("th[scope=col] button")].find((b) => b.textContent === focused)?.focus();
    };
    redraw();

    show(
        data.name,
        h(
            "div",
            { class: "row" },
            h(
                "div",
                { class: "periods", role: "group", "aria-label": "Dönem" },
                PERIODS.map(([value, label]) =>
                    h("button", {
                        "aria-pressed": String(period === value),
                        onclick: (event) =>
                            run(event, async () => {
                                period = value;
                                await reload();
                            }),
                    }, label)
                ),
            ),
            h("button", {
                class: "primary",
                onclick: () => packageDialog(classes, [Number(classId)], reload),
            }, "Deste dağıt"),
            waiting > 0 && !studentPicker() && h("button", { onclick: () => loginCards(classId, waiting) }, "Giriş kartları"),
        ),
        students.length === 0
            ? h("p", {}, "Bu sınıfta talebe yok.")
            : [
                h(
                    "section",
                    { class: "panel" },
                    h("h2", {}, `${students.length} talebeden ${active.length} kişi çalıştı`),
                    h("p", {}, `Toplam ${total("reviews")} kart, ${total("minutes")} dakika.`),
                    dayChart(history, "Sınıfın son 14 günde çalıştığı kartlar"),
                ),
                h(
                    "section",
                    { class: "panel" },
                    h("h2", {}, "Kim ne kadar çalıştı?"),
                    place,
                    h(
                        "p",
                        { class: "muted" },
                        "Hatırlama, daha önce görülen kartlarda doğru bilinenlerin payıdır."
                            + " Bir kartta 1 dakikadan uzun kalınan süre sayılmaz.",
                    ),
                    h("button", { onclick: () => downloadTable(data.name, students) }, "Tabloyu indir"),
                ),
                h(
                    "section",
                    { class: "panel" },
                    h("h2", {}, "En çok unutulan kartlar"),
                    hardest.length === 0
                        ? h("p", { class: "muted" }, "Bu dönemde sınıf destelerinde unutulan kart yok.")
                        : h(
                            "ol",
                            { class: "list" },
                            hardest.map((n) =>
                                h(
                                    "li",
                                    {},
                                    h("span", { class: "text" }, n.text || "Yalnız görsel ya da ses"),
                                    h("span", {}, `${n.answers} cevabın ${n.lapses} tanesi yanlış, ${n.students} talebe`),
                                )
                            ),
                        ),
                ),
            ],
        h(
            "section",
            { class: "panel" },
            h("h2", {}, "Sınıfın desteleri"),
            packages.length === 0
                ? h("p", { class: "muted" }, "Henüz deste yok. Deste dağıt düğmesiyle bir .apkg dosyası yükleyin.")
                : h(
                    "ul",
                    { class: "list" },
                    packages.map((p) =>
                        h(
                            "li",
                            {},
                            h(
                                "div",
                                { class: "text" },
                                h("strong", {}, p.title),
                                h(
                                    "div",
                                    { class: "muted" },
                                    `${number(p.cards)} kart, ${p.delivered} / ${students.length} talebeye ulaştı`
                                        + (p.failed ? `, ${p.failed} talebeye eklenemedi` : ""),
                                ),
                                h(
                                    "div",
                                    { class: "muted" },
                                    [new Date(p.created_at * 1000).toLocaleDateString("tr-TR"), p.uploaded_by].filter(Boolean).join(", "),
                                ),
                            ),
                            h("button", {
                                class: "danger",
                                onclick: () =>
                                    formDialog(
                                        `${p.title}: dağıtımı durdur`,
                                        h("p", {}, "Sınıfa yeni gelenler bu desteyi almaz. Alanların kartları ve çalışmaları silinmez."),
                                        "Dağıtımı durdur",
                                        async () => {
                                            await api("DELETE", `classes/${classId}/packages/${p.id}`);
                                            await reload();
                                        },
                                        true,
                                    ),
                            }, "Durdur"),
                        )
                    ),
                ),
        ),
    );
    main.className = "wide";
}
