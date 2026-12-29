// The last screen doubles as the searchable, no-JavaScript transcript.
function initReplays() {
    document.querySelectorAll(".pytask-replay:not([data-state])").forEach(root => {
        const template = root.querySelector("template");
        const timeline = JSON.parse(template.dataset.timeline);
        const lines = template.content.children;
        const autoplay = matchMedia("(prefers-reduced-motion: no-preference)").matches;
        root.dataset.state = autoplay ? "waiting" : "finished";
        const screen = document.createElement("pre");
        screen.hidden = true;
        screen.setAttribute("aria-hidden", "true");
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = autoplay ? "Play" : "Replay";
        root.append(screen, button);
        let timer = null;
        let index = 0;
        let deadline = 0;
        let remaining = 0;

        function step() {
            if (index === timeline.length || !root.isConnected) {
                index = 0;
                timer = null;
                root.dataset.state = "finished";
                screen.hidden = true;
                screen.replaceChildren();
                button.textContent = "Replay";
                return;
            }
            const [duration, count, changes] = timeline[index++];
            while (screen.childElementCount > count) screen.lastElementChild.remove();
            while (screen.childElementCount < count) screen.append(document.createElement("span"));
            for (const [row, line, length] of changes) {
                const target = screen.children[row];
                if (length !== undefined) target.textContent = lines[line].textContent.slice(0, length);
                else target.replaceChildren(...lines[line].cloneNode(true).childNodes);
            }
            screen.hidden = false;
            deadline += duration;
            timer = setTimeout(step, Math.max(0, deadline - performance.now()));
        }

        function play() {
            observer?.disconnect();
            root.dataset.state = "playing";
            button.textContent = "Pause";
            deadline = performance.now() + remaining;
            if (index) timer = setTimeout(step, remaining);
            else step();
            remaining = 0;
        }

        button.addEventListener("click", () => {
            if (timer !== null) {
                clearTimeout(timer);
                remaining = Math.max(0, deadline - performance.now());
                timer = null;
                button.textContent = "Resume";
            } else {
                play();
            }
        });
        let observer;
        if (autoplay) {
            observer = new IntersectionObserver(entries => {
                if (!index && entries.some(entry => entry.isIntersecting)) play();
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
