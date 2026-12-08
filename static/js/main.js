/**
 * main.js — Global JavaScript
 * Smart College Indoor Navigation System
 *
 * Responsibilities:
 *   1. Mobile nav hamburger toggle
 *   2. Smooth scroll for in-page anchor links
 *   3. Active nav link highlighting
 *   4. Subtle page-to-page navigation transition (respects reduced motion)
 */

'use strict';

/* --------------------------------------------------------------------------
   1. Mobile Navigation Toggle
   -------------------------------------------------------------------------- */
(function initMobileNav() {
  const toggle  = document.getElementById('nav-toggle');
  const menu    = document.getElementById('nav-menu');

  if (!toggle || !menu) return;

  toggle.addEventListener('click', () => {
    const isOpen = menu.classList.toggle('is-open');
    toggle.setAttribute('aria-expanded', String(isOpen));
  });

  menu.querySelectorAll('a').forEach(link => {
    link.addEventListener('click', () => {
      menu.classList.remove('is-open');
      toggle.setAttribute('aria-expanded', 'false');
    });
  });

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && menu.classList.contains('is-open')) {
      menu.classList.remove('is-open');
      toggle.setAttribute('aria-expanded', 'false');
      toggle.focus();
    }
  });

  document.addEventListener('click', (e) => {
    if (!toggle.contains(e.target) && !menu.contains(e.target)) {
      menu.classList.remove('is-open');
      toggle.setAttribute('aria-expanded', 'false');
    }
  });
}());


/* --------------------------------------------------------------------------
   2. Smooth Scroll for In-Page Anchor Links
   -------------------------------------------------------------------------- */
(function initSmoothScroll() {
  document.querySelectorAll('a[href^="#"]').forEach(anchor => {
    anchor.addEventListener('click', (e) => {
      const targetId = anchor.getAttribute('href').slice(1);
      const target   = document.getElementById(targetId);

      if (!target) return;

      e.preventDefault();
      target.scrollIntoView({ behavior: 'smooth', block: 'start' });

      // Update URL hash without triggering a jump
      history.pushState(null, '', `#${targetId}`);

      // Move focus to the section for keyboard / screen-reader users
      if (!target.hasAttribute('tabindex')) {
        target.setAttribute('tabindex', '-1');
      }
      target.focus({ preventScroll: true });
    });
  });
}());


/* --------------------------------------------------------------------------
   5. Active Nav Link — Mark current page link (fallback for server-side)
   -------------------------------------------------------------------------- */
(function initActiveNavLink() {
  const currentPath = window.location.pathname.replace(/\/$/, '') || '/';

  document.querySelectorAll('.nav-links a').forEach(link => {
    const linkPath = new URL(link.href, window.location.origin)
                       .pathname.replace(/\/$/, '') || '/';

    if (linkPath === currentPath) {
      link.classList.add('active');
      link.setAttribute('aria-current', 'page');
    }
  });
}());


/* --------------------------------------------------------------------------
   6. Subtle Page-to-Page Navigation Transition (respects reduced motion)
   -------------------------------------------------------------------------- */
(function initPageTransitions() {
  const reducedMotion = typeof window.matchMedia === 'function'
    && window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  // Ensure bfcache back/forward navigation always restores visible state
  window.addEventListener('pageshow', () => {
    document.body.classList.remove('is-page-leaving');
  });

  if (reducedMotion) return;

  document.addEventListener('click', (e) => {
    if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) {
      return;
    }
    const anchor = e.target instanceof Element ? e.target.closest('a[href]') : null;
    if (!anchor) return;
    if (anchor.hasAttribute('download') || (anchor.target && anchor.target !== '_self')) return;

    const rawHref = anchor.getAttribute('href') || '';
    if (!rawHref || rawHref.startsWith('#') || rawHref.startsWith('mailto:') || rawHref.startsWith('tel:') || rawHref.startsWith('javascript:')) {
      return;
    }

    let url;
    try {
      url = new URL(anchor.href, window.location.origin);
    } catch (_) {
      return;
    }
    if (url.origin !== window.location.origin) return;
    if (url.pathname === window.location.pathname && url.search === window.location.search) return;

    e.preventDefault();
    document.body.classList.add('is-page-leaving');
    window.setTimeout(() => {
      window.location.href = url.href;
    }, 115);
  });
}());
