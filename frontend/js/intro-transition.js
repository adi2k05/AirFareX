(() => {
    const intro = document.getElementById("airfarex-intro");
    if (!intro) return;

    const MIN_DURATION_MS = 2400;
    const startTime = Date.now();
    let finished = false;

    const stepEls = Array.from(intro.querySelectorAll("[data-step]"));
    const progressBar = intro.querySelector(".afx-intro-bar-fill");
    const statusLabel = intro.querySelector(".afx-intro-status");
    const pctLabel = intro.querySelector(".afx-intro-pct");

    const stages = [
        "Scraping & syncing *airfare_index.db shards across 20 routes...",
        "Inspecting nonstop fare records & carrier hygiene with lens...",
        "Computing matched-item Jevons index & warming RAM cache...",
    ];

    const updateUI = (elapsedMs) => {
        const ratio = Math.max(0, Math.min(1, elapsedMs / MIN_DURATION_MS));
        const pct = Math.round(ratio * 100);

        if (progressBar) {
            progressBar.style.width = `${(ratio * 100).toFixed(1)}%`;
        }
        if (pctLabel) {
            pctLabel.textContent = `${pct}%`;
        }

        const idx = Math.min(stages.length - 1, Math.floor(ratio * stages.length));
        if (statusLabel) {
            statusLabel.textContent = stages[idx];
        }

        stepEls.forEach((el, i) => {
            el.classList.remove("is-active", "is-done");
            if (i < idx) el.classList.add("is-done");
            else if (i === idx) el.classList.add("is-active");
        });
    };

    // Start asynchronous background data preloading immediately
    const preloadEndpoints = [
        "/api/dashboard/bootstrap",
        "/api/dashboard/overview",
        "/api/dashboard/index-analytics",
        "/api/dashboard/route-intelligence",
        "/api/dashboard/lead-time",
    ];

    const asyncPreload = Promise.allSettled(
        preloadEndpoints.map(async (endpoint) => {
            try {
                if (typeof window.apiGet === "function") {
                    return await window.apiGet(endpoint);
                }
                const resp = await fetch(endpoint, { cache: "default" });
                if (resp.ok) return await resp.json();
            } catch (_) {
                // Continue cleanly even if a secondary endpoint is warming up
            }
            return null;
        })
    );

    updateUI(0);

    const timerId = window.setInterval(() => {
        if (finished) return;
        const elapsed = Date.now() - startTime;
        updateUI(elapsed);
        if (elapsed >= MIN_DURATION_MS) {
            window.clearInterval(timerId);
        }
    }, 35);

    const finishIntro = () => {
        if (finished) return;
        finished = true;
        window.clearInterval(timerId);

        if (progressBar) progressBar.style.width = "100%";
        if (pctLabel) pctLabel.textContent = "100%";
        if (statusLabel) statusLabel.textContent = "Analysis ready — opening AirFareX";
        stepEls.forEach((el) => {
            el.classList.remove("is-active");
            el.classList.add("is-done");
        });

        intro.classList.add("is-leaving");
        window.setTimeout(() => {
            intro.remove();
        }, 650);
    };

    const minDurationPromise = new Promise((resolve) => {
        window.setTimeout(resolve, MIN_DURATION_MS);
    });

    // Wait for BOTH minimum animation duration AND async background preload
    Promise.all([minDurationPromise, asyncPreload]).then(finishIntro);

    // Safety fallback
    window.setTimeout(finishIntro, 6500);
})();