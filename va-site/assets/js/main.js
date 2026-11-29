/* ==========================================================================
   main.js — progressive enhancements. The site is readable without it;
   this file adds config binding, navigation, motion and the contact form.
   No dependencies.
   ========================================================================== */
(function () {
  "use strict";

  const cfg = window.SITE_CONFIG || {};
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  const get = (obj, path) => path.split(".").reduce((o, k) => (o == null ? o : o[k]), obj);
  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  document.documentElement.classList.remove("no-js");

  /* ------------------------------------------------------------------------
     1. Link builders and config binding
     ------------------------------------------------------------------------ */
  const links = {
    email: (subject) => `mailto:${cfg.email}${subject ? `?subject=${encodeURIComponent(subject)}` : ""}`,
    whatsapp: (text) => `https://wa.me/${cfg.whatsappNumber}?text=${encodeURIComponent(text || cfg.whatsappMessage || "")}`,
    linkedin: () => cfg.linkedinUrl,
    booking: () => cfg.bookingUrl
  };

  function bindConfig() {
    // Text values: <span data-site="email"></span>
    $$("[data-site]").forEach((el) => {
      const val = get(cfg, el.dataset.site);
      if (val != null && val !== "") el.textContent = val;
    });

    // Links: <a data-site-href="whatsapp" data-wa-text="optional message">
    $$("[data-site-href]").forEach((el) => {
      const type = el.dataset.siteHref;
      const build = links[type];
      if (!build) return;
      const href = build(el.dataset.waText || el.dataset.subject);
      if (href) el.setAttribute("href", href);
      if (type === "whatsapp" || type === "linkedin" || type === "booking") {
        el.setAttribute("target", "_blank");
        el.setAttribute("rel", "noopener");
      }
    });

    // Prices: <span data-price="starter.monthly"></span>
    $$("[data-price]").forEach((el) => {
      const val = get(cfg.pricing || {}, el.dataset.price);
      if (val != null) el.textContent = val;
    });
    $$("[data-currency]").forEach((el) => (el.textContent = cfg.currencySymbol || "$"));

    // Working hours table: <tbody data-hours></tbody>
    $$("[data-hours]").forEach((tbody) => {
      if (!Array.isArray(cfg.hours)) return;
      tbody.innerHTML = "";
      cfg.hours.forEach(({ days, time }) => {
        const tr = document.createElement("tr");
        const d = document.createElement("td");
        const t = document.createElement("td");
        d.textContent = days;
        t.textContent = time;
        tr.append(d, t);
        tbody.append(tr);
      });
    });

    // Sample notices and optional sections
    const flags = { pricing: cfg.pricingIsSample, testimonials: cfg.testimonialsAreSample };
    $$("[data-sample-notice]").forEach((el) => { el.hidden = flags[el.dataset.sampleNotice] === false; });
    $$("[data-show]").forEach((el) => {
      if (el.dataset.show === "testimonials" && cfg.showTestimonials === false) el.hidden = true;
    });
    $$("[data-requires='booking']").forEach((el) => { if (!cfg.bookingUrl) el.hidden = true; });

    $$("[data-year]").forEach((el) => (el.textContent = new Date().getFullYear()));
  }

  /* ------------------------------------------------------------------------
     2. Header: active link, scrolled state, mobile menu
     ------------------------------------------------------------------------ */
  function initHeader() {
    const header = $(".site-header");
    const page = (location.pathname.split("/").pop() || "index.html").replace(/\.html$/, "") || "index";
    $$("[data-nav]").forEach((a) => {
      if (a.dataset.nav === page) a.setAttribute("aria-current", "page");
    });

    const onScroll = () => header && header.classList.toggle("is-scrolled", window.scrollY > 8);
    onScroll();
    window.addEventListener("scroll", onScroll, { passive: true });

    const toggle = $(".menu-toggle");
    const panel = $("#mobile-nav");
    if (!toggle || !panel) return;

    const setOpen = (open) => {
      toggle.setAttribute("aria-expanded", String(open));
      toggle.setAttribute("aria-label", open ? "Close menu" : "Open menu");
      panel.classList.toggle("is-open", open);
      panel.inert = !open;
      document.body.classList.toggle("nav-open", open);
      if (open) { const first = $("a", panel); first && first.focus(); }
    };
    panel.inert = true;
    toggle.addEventListener("click", () => setOpen(toggle.getAttribute("aria-expanded") !== "true"));
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && panel.classList.contains("is-open")) { setOpen(false); toggle.focus(); }
    });
    $$("a", panel).forEach((a) => a.addEventListener("click", () => setOpen(false)));
    window.matchMedia("(min-width: 960px)").addEventListener("change", (e) => e.matches && setOpen(false));
  }

  /* ------------------------------------------------------------------------
     3. Scroll reveal (skipped when reduced motion is requested)
     ------------------------------------------------------------------------ */
  function initReveal() {
    const items = $$(".reveal");
    if (reducedMotion || !("IntersectionObserver" in window)) {
      items.forEach((el) => el.classList.add("is-visible"));
      return;
    }
    const io = new IntersectionObserver((entries) => {
      entries.forEach((entry) => {
        if (entry.isIntersecting) { entry.target.classList.add("is-visible"); io.unobserve(entry.target); }
      });
    }, { rootMargin: "0px 0px -8% 0px", threshold: 0.08 });
    items.forEach((el) => io.observe(el));
  }

  /* ------------------------------------------------------------------------
     4. Floating WhatsApp button: hide while the footer is in view
     ------------------------------------------------------------------------ */
  function initFloat() {
    const btn = $(".wa-float");
    const footer = $(".site-footer");
    if (!btn || !footer || !("IntersectionObserver" in window)) return;
    new IntersectionObserver(([e]) => btn.classList.toggle("is-hidden", e.isIntersecting), { threshold: 0.15 }).observe(footer);
  }

  /* ------------------------------------------------------------------------
     5. Services page: highlight the category in view
     ------------------------------------------------------------------------ */
  function initScrollSpy() {
    const nav = $(".svc-index");
    if (!nav || !("IntersectionObserver" in window)) return;
    const map = new Map($$("a[href^='#']", nav).map((a) => [a.getAttribute("href").slice(1), a]));
    const io = new IntersectionObserver((entries) => {
      entries.forEach((entry) => {
        if (!entry.isIntersecting) return;
        map.forEach((a) => a.classList.remove("is-active"));
        const link = map.get(entry.target.id);
        link && link.classList.add("is-active");
      });
    }, { rootMargin: "-35% 0px -60% 0px" });
    map.forEach((_, id) => { const s = document.getElementById(id); s && io.observe(s); });
  }

  /* ------------------------------------------------------------------------
     6. Portfolio filter
     ------------------------------------------------------------------------ */
  function initFilter() {
    const bar = $(".filter-bar");
    if (!bar) return;
    const buttons = $$(".filter-btn", bar);
    const items = $$("[data-category]");
    const status = $("#filter-status");
    bar.addEventListener("click", (e) => {
      const btn = e.target.closest(".filter-btn");
      if (!btn) return;
      const f = btn.dataset.filter;
      buttons.forEach((b) => b.setAttribute("aria-pressed", String(b === btn)));
      let shown = 0;
      items.forEach((item) => {
        const match = f === "all" || item.dataset.category.split(" ").includes(f);
        item.hidden = !match;
        if (match) shown++;
      });
      if (status) status.textContent = `Showing ${shown} project${shown === 1 ? "" : "s"}`;
    });
  }

  /* ------------------------------------------------------------------------
     7. Contact form: validation + delivery (endpoint, email app or WhatsApp)
     ------------------------------------------------------------------------ */
  function initForm() {
    const form = $("#inquiry-form");
    if (!form) return;
    const status = $("#form-status");
    const submit = $("button[type='submit']", form);

    // Preselect service / package from the URL: contact.html?service=admin&plan=starter
    const params = new URLSearchParams(location.search);
    const svc = params.get("service");
    const plan = params.get("plan");
    if (svc && form.service) {
      const opt = $(`option[value='${CSS.escape(svc)}']`, form.service);
      if (opt) form.service.value = svc;
    }
    if (plan && form.engagement) {
      const radio = $(`input[name='engagement'][value='${CSS.escape(plan)}']`, form);
      if (radio) radio.checked = true;
    }

    const rules = {
      name: (v) => (v.trim().length >= 2 ? "" : "Please enter your name."),
      email: (v) => (/^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/.test(v.trim()) ? "" : "Please enter a valid email address."),
      service: (v) => (v ? "" : "Please choose the type of support you need."),
      message: (v) => (v.trim().length >= 20 ? "" : "A sentence or two about the work helps me reply properly (20 characters minimum).")
    };

    const showError = (name, msg) => {
      const input = form.elements[name];
      const field = input && input.closest(".field");
      const out = $(`#${name}-error`);
      if (!field || !out) return;
      field.classList.toggle("has-error", !!msg);
      input.setAttribute("aria-invalid", msg ? "true" : "false");
      out.textContent = msg;
    };

    const validate = () => {
      let firstInvalid = null;
      Object.entries(rules).forEach(([name, rule]) => {
        const input = form.elements[name];
        if (!input) return;
        const msg = rule(input.value || "");
        showError(name, msg);
        if (msg && !firstInvalid) firstInvalid = input;
      });
      return firstInvalid;
    };

    Object.keys(rules).forEach((name) => {
      const input = form.elements[name];
      if (!input) return;
      input.addEventListener("blur", () => input.value && showError(name, rules[name](input.value)));
      input.addEventListener("input", () => input.closest(".field").classList.contains("has-error") && showError(name, rules[name](input.value)));
    });

    const summary = () => {
      const d = new FormData(form);
      const engagement = d.get("engagement") || "Not sure yet";
      const serviceLabel = form.service.options[form.service.selectedIndex]?.text || "";
      return {
        subject: `New enquiry: ${serviceLabel} (${d.get("name")})`,
        body: [
          `Name: ${d.get("name")}`,
          `Email: ${d.get("email")}`,
          d.get("company") ? `Business: ${d.get("company")}` : null,
          `Support needed: ${serviceLabel}`,
          `Engagement: ${engagement}`,
          d.get("start") ? `Preferred start: ${d.get("start")}` : null,
          "",
          d.get("message")
        ].filter((l) => l !== null).join("\n")
      };
    };

    const setStatus = (type, html) => {
      status.className = `form-status ${type ? `is-${type}` : ""}`;
      status.innerHTML = html;
      status.focus();
    };

    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      if (form.elements["_gotcha"] && form.elements["_gotcha"].value) return; // bot
      const invalid = validate();
      if (invalid) {
        setStatus("error", "Please check the highlighted fields.");
        invalid.focus();
        return;
      }

      const { subject, body } = summary();

      // No endpoint configured: hand the message to the visitor's email app.
      if (!cfg.formEndpoint) {
        window.location.href = `mailto:${cfg.email}?subject=${encodeURIComponent(subject)}&body=${encodeURIComponent(body)}`;
        setStatus("success", `Your email app should open with the message ready to send. If nothing happens, email <a href="mailto:${cfg.email}">${cfg.email}</a> or use WhatsApp below.`);
        return;
      }

      submit.disabled = true;
      const label = submit.innerHTML;
      submit.textContent = "Sending…";
      try {
        const data = new FormData(form);
        data.append("_subject", subject);
        if (cfg.web3formsAccessKey) { data.append("access_key", cfg.web3formsAccessKey); data.append("subject", subject); }
        const res = await fetch(cfg.formEndpoint, { method: "POST", body: data, headers: { Accept: "application/json" } });
        if (!res.ok) throw new Error(String(res.status));
        form.reset();
        setStatus("success", `<strong>Thank you, your enquiry is in.</strong> I'll reply ${cfg.responseTime || "soon"} with next steps and a time for a short discovery call.`);
      } catch (err) {
        setStatus("error", `The message couldn't be sent just now. Please email <a href="mailto:${cfg.email}">${cfg.email}</a> or message me on WhatsApp.`);
      } finally {
        submit.disabled = false;
        submit.innerHTML = label;
      }
    });

    // "Send on WhatsApp instead": same content, opened in WhatsApp
    const waBtn = $("#send-whatsapp");
    if (waBtn) {
      waBtn.addEventListener("click", () => {
        const invalid = validate();
        if (invalid) { setStatus("error", "Please check the highlighted fields."); invalid.focus(); return; }
        const { body } = summary();
        window.open(links.whatsapp(`Hello, I'm getting in touch through your website.\n\n${body}`), "_blank", "noopener");
      });
    }
  }

  /* ------------------------------------------------------------------------ */
  bindConfig();
  initHeader();
  initReveal();
  initFloat();
  initScrollSpy();
  initFilter();
  initForm();
})();
