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

    const injectSideSourceBadges = () => {
        if (intro.querySelector(".afx-side-sources-layer")) return;

        const leftSources = [
            { code: "MMT", name: "MakeMyTrip", accent: "#ef4444", top: "16%", left: "3.5%", scale: 0.96, depth: 0.65, phase: 0.0 },
            { code: "CT", name: "Cleartrip", accent: "#f97316", top: "34%", left: "6.5%", scale: 1.02, depth: 0.85, phase: 1.1 },
            { code: "GI", name: "Goibibo", accent: "#38bdf8", top: "53%", left: "3.2%", scale: 0.94, depth: 0.60, phase: 2.2 },
            { code: "EMT", name: "EaseMyTrip", accent: "#0ea5e9", top: "71%", left: "7.0%", scale: 0.98, depth: 0.75, phase: 0.7 },
            { code: "YT", name: "Yatra", accent: "#e11d48", top: "84%", left: "4.0%", scale: 0.90, depth: 0.50, phase: 1.8 },
        ];

        const rightSources = [
            { code: "6E", name: "IndiGo", accent: "#3b82f6", top: "17%", right: "3.5%", scale: 1.02, depth: 0.85, phase: 0.5 },
            { code: "AI", name: "Air India", accent: "#f59e0b", top: "36%", right: "6.8%", scale: 0.96, depth: 0.68, phase: 1.6 },
            { code: "IX", name: "Air India Exp", accent: "#fb923c", top: "54%", right: "3.2%", scale: 0.94, depth: 0.62, phase: 2.6 },
            { code: "QP", name: "Akasa Air", accent: "#f97316", top: "72%", right: "7.0%", scale: 0.98, depth: 0.74, phase: 1.2 },
            { code: "SG", name: "SpiceJet", accent: "#ec4899", top: "85%", right: "4.0%", scale: 0.90, depth: 0.50, phase: 2.1 },
        ];

        const style = document.createElement("style");
        style.id = "afx-side-sources-style";
        style.textContent = `
            .afx-side-sources-layer {
                position: absolute;
                inset: 0;
                pointer-events: none;
                overflow: hidden;
                z-index: 1;
            }
            .afx-source-pill {
                position: absolute;
                display: inline-flex;
                align-items: center;
                gap: 9px;
                padding: 8px 13px;
                border-radius: 999px;
                background: rgba(15, 23, 42, 0.58);
                border: 1px solid rgba(148, 163, 184, 0.22);
                box-shadow: 0 10px 26px rgba(2, 6, 23, 0.35), inset 0 1px 0 rgba(255, 255, 255, 0.08);
                backdrop-filter: blur(8px);
                -webkit-backdrop-filter: blur(8px);
                color: #e2e8f0;
                font-family: inherit;
                font-size: 12px;
                letter-spacing: 0.01em;
                opacity: var(--pill-opacity, 0.65);
                transform: translate3d(0, 0, 0) scale(var(--pill-scale, 1));
                transition: opacity 0.35s ease, border-color 0.35s ease, box-shadow 0.35s ease;
                will-change: transform, opacity;
            }
            .afx-source-pill.is-pulsing {
                opacity: 0.95;
                border-color: var(--pill-accent, #38bdf8);
                box-shadow: 0 0 22px color-mix(in srgb, var(--pill-accent, #38bdf8) 45%, transparent);
            }
            .afx-source-badge {
                display: inline-flex;
                align-items: center;
                justify-content: center;
                min-width: 26px;
                height: 22px;
                padding: 0 6px;
                border-radius: 999px;
                font-size: 10.5px;
                font-weight: 700;
                letter-spacing: 0.04em;
                color: #ffffff;
                background: var(--pill-accent, #2563eb);
            }
            .afx-source-name {
                font-weight: 500;
                color: rgba(241, 245, 249, 0.88);
                white-space: nowrap;
            }
            @media (max-width: 1120px) {
                .afx-side-sources-layer {
                    display: none;
                }
            }
        `;

        const layer = document.createElement("div");
        layer.className = "afx-side-sources-layer";
        layer.setAttribute("aria-hidden", "true");

        const allSpecs = [...leftSources, ...rightSources];
        const pillEntries = allSpecs.map((spec, i) => {
            const el = document.createElement("div");
            el.className = "afx-source-pill";
            el.style.top = spec.top;
            if (spec.left) el.style.left = spec.left;
            if (spec.right) el.style.right = spec.right;
            el.style.setProperty("--pill-accent", spec.accent);
            el.style.setProperty("--pill-scale", String(spec.scale));
            el.style.setProperty("--pill-opacity", String(spec.depth));

            const badge = document.createElement("span");
            badge.className = "afx-source-badge";
            badge.textContent = spec.code;

            const label = document.createElement("span");
            label.className = "afx-source-name";
            label.textContent = spec.name;

            el.append(badge, label);
            layer.appendChild(el);
            return { el, spec, index: i };
        });

        intro.prepend(style, layer);

        const animatePills = (elapsedMs) => {
            if (finished) return;
            const sec = elapsedMs / 1000;
            const activePulseIdx = Math.floor(sec * 2.2) % pillEntries.length;

            pillEntries.forEach(({ el, spec, index }) => {
                const floatY = Math.sin(sec * 1.45 + spec.phase) * 9;
                const driftX = Math.cos(sec * 0.9 + spec.phase) * 4;
                el.style.transform = `translate3d(${driftX.toFixed(1)}px, ${floatY.toFixed(1)}px, 0) scale(${spec.scale})`;
                el.classList.toggle("is-pulsing", index === activePulseIdx);
            });
        };

        animatePills(0);
        return animatePills;
    };

    const animatePills = injectSideSourceBadges();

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

        if (typeof animatePills === "function") {
            animatePills(elapsedMs);
        }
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
            const injectedStyle = document.getElementById("afx-side-sources-style");
            if (injectedStyle) injectedStyle.remove();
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