// The last screen doubles as the searchable, no-JavaScript transcript.
function initReplays() {
    document.querySelectorAll(".pytask-replay:not([data-ready])").forEach(root => {
        const transcript = root.querySelector(".transcript");
        const frames = [...root.querySelector("template").content.querySelectorAll("pre")];
        if (!frames.length) return;
        root.dataset.ready = "true";
        const screen = document.createElement("pre");
        screen.hidden = true;
        screen.setAttribute("aria-hidden", "true");
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = "Replay";
        root.append(screen, button);
        let timer;
        let index = 0;
        function step() {
            if (index === frames.length || !root.isConnected) {
                index = 0;
                timer = null;
                transcript.hidden = false;
                screen.hidden = true;
                button.textContent = "Replay";
                return;
            }
            transcript.hidden = true;
            screen.hidden = false;
            screen.replaceChildren(...frames[index++].cloneNode(true).childNodes);
            button.textContent = "Pause";
            timer = setTimeout(step, index === 1 ? 700 : 450);
        }
        button.addEventListener("click", () => {
            if (timer) {
                clearTimeout(timer);
                timer = null;
                button.textContent = "Resume";
            } else {
                step();
            }
        });
        if (!matchMedia("(prefers-reduced-motion: reduce)").matches) {
            const observer = new IntersectionObserver(entries => {
                if (entries.some(entry => entry.isIntersecting)) {
                    observer.disconnect();
                    if (!index) step();
                }
            });
            observer.observe(root);
        }
    });
}

if (typeof document$ !== "undefined") {
    document$.subscribe(initReplays);
} else {
    initReplays();
}
