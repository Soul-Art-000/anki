/* Copyright: Anki Software, LLC and contributors
License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html */

// Runs inside the sandboxed card frame. It has no access to the app; the two only
// exchange messages.

(function() {
    let side = "question";
    let audio = { q: [], a: [] };
    let current = null;
    let playId = 0;

    function send(message) {
        parent.postMessage(message, "*");
    }

    function flip(direction = 1) {
        send({
            type: "flip",
            direction,
            typed: document.getElementById("typeans")?.value ?? "",
        });
    }

    // Anki's reviewer.js reports events this way
    window.bridgeCommand = window.pycmd = (command) => {
        if (command === "ans") {
            flip();
        }
        return false;
    };

    function stopAudio() {
        playId++;
        current?.pause();
        current = null;
        document.getElementById("av").replaceChildren();
        window.speechSynthesis?.cancel();
    }

    function playOne(tag) {
        return new Promise((resolve) => {
            if (tag.type === "tts") {
                if (!window.speechSynthesis) {
                    resolve();
                    return;
                }
                const speech = new SpeechSynthesisUtterance(tag.text);
                speech.lang = tag.lang;
                speech.rate = tag.speed || 1;
                speech.onend = speech.onerror = () => resolve();
                speechSynthesis.speak(speech);
                return;
            }
            const isVideo = /\.(mp4|webm|mov|mkv|m4v|ogv)$/i.test(tag.name);
            const player = document.createElement(isVideo ? "video" : "audio");
            player.src = encodeURIComponent(tag.name);
            if (isVideo) {
                player.controls = true;
                player.playsInline = true;
                document.getElementById("av").replaceChildren(player);
            }
            player.onended = player.onerror = () => resolve();
            current = player;
            // the browser may refuse to autoplay; the play button still works
            player.play().catch(() => resolve());
        });
    }

    async function play(tags) {
        stopAudio();
        const id = playId;
        for (const tag of tags) {
            await playOne(tag);
            if (id !== playId) {
                return;
            }
        }
    }

    function show(message) {
        side = message.side;
        stopAudio();
        if (side === "question") {
            audio = { q: message.audio, a: [] };
            _showQuestion(message.html, "", message.body_class);
        } else {
            audio = { q: message.question_audio, a: message.audio };
            _showAnswer(message.html, message.body_class);
        }
        // runs once the card's images and math have been drawn
        _queueAction(() => send({ type: "shown" }));
        if (message.autoplay && message.audio.length) {
            play(message.audio);
        }
    }

    window.addEventListener("message", (event) => {
        if (event.source !== parent) {
            return;
        }
        if (event.data.type === "show") {
            show(event.data);
        } else if (event.data.type === "collect") {
            flip();
        } else if (event.data.type === "replay") {
            play(side === "question" ? audio.q : audio.a);
        }
    });

    document.addEventListener("click", (event) => {
        const button = event.target.closest?.(".replay");
        if (button) {
            const tag = audio[button.dataset.side]?.[button.dataset.index];
            if (tag) {
                play([tag]);
            }
            return;
        }
        // links would otherwise replace the card
        const link = event.target.closest?.("a[href]");
        if (link && /^https?:/i.test(link.getAttribute("href"))) {
            event.preventDefault();
            window.open(link.href, "_blank", "noopener,noreferrer");
        }
    });

    document.addEventListener("keydown", (event) => {
        if (event.target.id === "typeans" && event.key === "Enter" && !event.isComposing) {
            event.preventDefault();
            flip();
            return;
        }
        const editable = event.target.closest?.("input, textarea, select, button, [contenteditable]");
        if (editable || event.ctrlKey || event.metaKey || event.altKey) {
            return;
        }
        if ([" ", "Enter", "1", "2", "3", "4", "r", "f"].includes(event.key)) {
            event.preventDefault();
            send({ type: "key", key: event.key });
        }
    });

    // Tapping the card or dragging it sideways turns it over. The app moves the card, so
    // screen coordinates are used: those relative to the frame would shift with it.
    const interactive = "a, button, input, select, textarea, label, audio, video, [contenteditable], [tabindex]";
    let drag = null;

    function endDrag(event) {
        if (!drag) {
            return;
        }
        const x = event.screenX - drag.x;
        const up = event.type === "pointerup";
        const swiped = up && drag.horizontal && Math.abs(x) >= Math.min(100, innerWidth * 0.23);
        const tapped = up && !drag.horizontal && Math.abs(x) < 12
            && Math.abs(event.screenY - drag.y) < 12 && getSelection().isCollapsed;
        drag = null;
        send({ type: "drag", x: 0 });
        if (swiped || tapped) {
            flip(swiped && x < 0 ? -1 : 1);
        }
    }

    document.addEventListener("pointerdown", (event) => {
        if (
            event.isPrimary && event.button === 0
            && !event.target.closest?.(interactive)
        ) {
            drag = { x: event.screenX, y: event.screenY, horizontal: false };
        }
    });
    document.addEventListener("pointermove", (event) => {
        if (!drag || !event.isPrimary) {
            return;
        }
        const x = event.screenX - drag.x;
        const y = event.screenY - drag.y;
        if (!drag.horizontal) {
            if (Math.abs(y) >= 12 && Math.abs(y) >= Math.abs(x)) {
                drag = null;
                return;
            }
            if (Math.abs(x) < 12) {
                return;
            }
            drag.horizontal = true;
            document.documentElement.setPointerCapture(event.pointerId);
            getSelection()?.removeAllRanges();
        }
        event.preventDefault();
        send({ type: "drag", x });
    });
    document.addEventListener("pointerup", endDrag);
    document.addEventListener("pointercancel", endDrag);
    document.addEventListener("dragstart", (event) => event.preventDefault());

    window.cardFrameReady = () => send({ type: "ready" });
})();
