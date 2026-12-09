import { drag, spring, rubberband } from './gesture.js';

(function() {
    'use strict';

    const BREAKPOINT_MOBILE = 640;
    const STORAGE_SIDEBAR_COLLAPSED = 'servicemonitor:sidebar-collapsed';
    const CSS_CLASSES = {
        SIDEBAR_OPEN: 'sidebar--open',
        SIDEBAR_CLOSED: 'sidebar--closed',
        SIDEBAR_COLLAPSED: 'sidebar--collapsed',
        OVERLAY_VISIBLE: 'sidebar-overlay--visible',
        HIDDEN: 'hidden',
    };

    const state = {
        isSidebarCollapsed: loadSidebarState(),
        isMobileSidebarOpen: false,
    };

    const DRAWER_OPEN = { duration: 0.5, bounce: 0 };
    const DRAWER_CLOSE = { duration: 0.35, bounce: 0 };
    const DRAWER_SNAP_BACK = { duration: 0.35, bounce: 0.15 };
    const DRAWER_DISMISS_FRACTION = 0.4;
    const DRAWER_DISMISS_VELOCITY = 500;

    const drawer = { x: 0, anim: null, stopDrag: null };

    function isMobile() {
        return window.innerWidth < BREAKPOINT_MOBILE;
    }

    function loadSidebarState() {
        try {
            return localStorage.getItem(STORAGE_SIDEBAR_COLLAPSED) === 'true';
        } catch {
            return false;
        }
    }

    function saveSidebarState(collapsed) {
        try {
            localStorage.setItem(STORAGE_SIDEBAR_COLLAPSED, String(collapsed));
        } catch {
            // Ignore quota / private-mode failures.
        }
    }

    function setDrawerX(sidebar, overlay, x) {
        drawer.x = x;
        sidebar.style.transform = `translate3d(${x}px, 0, 0)`;
        if (overlay) {
            const shown = 1 - Math.min(Math.max(-x / sidebar.offsetWidth, 0), 1);
            overlay.style.opacity = String(shown);
        }
    }

    function clearDrawerStyles(sidebar, overlay) {
        sidebar.style.removeProperty('transform');
        overlay?.style.removeProperty('opacity');
    }

    function animateDrawer(sidebar, overlay, target, options, onComplete) {
        drawer.anim?.stop();
        drawer.anim = spring(drawer.x, target, {
            ...options,
            onUpdate: (x) => setDrawerX(sidebar, overlay, x),
            onComplete,
        });
    }

    function attachDrawerDrag(sidebar, overlay) {
        let base = 0;
        drawer.stopDrag = drag(sidebar, {
            axis: 'x',
            onStart() {
                drawer.anim?.stop();
                base = drawer.x;
            },
            onMove(dx) {
                const next = base + dx;
                setDrawerX(sidebar, overlay, next > 0 ? rubberband(next, sidebar.offsetWidth) : next);
            },
            onEnd({ velocity }) {
                const dismissed = -drawer.x > sidebar.offsetWidth * DRAWER_DISMISS_FRACTION
                    || velocity < -DRAWER_DISMISS_VELOCITY;
                if (dismissed) {
                    closeMobileSidebar({ velocity });
                } else {
                    animateDrawer(sidebar, overlay, 0, { ...DRAWER_SNAP_BACK, velocity },
                        () => clearDrawerStyles(sidebar, overlay));
                }
            },
        });
    }

    function detachDrawerDrag() {
        drawer.stopDrag?.();
        drawer.stopDrag = null;
    }

    function openMobileSidebar() {
        const sidebar = document.getElementById('sidebar');
        if (!sidebar) return;
        const sidebarOverlay = document.getElementById('sidebarOverlay');
        const mobileHamburger = document.getElementById('mobileHamburger');
        const sidebarClose = document.getElementById('sidebarClose');

        if (!drawer.anim || drawer.anim.done) drawer.x = -sidebar.offsetWidth;
        setDrawerX(sidebar, sidebarOverlay, drawer.x);

        state.isMobileSidebarOpen = true;
        sidebar.classList.remove(CSS_CLASSES.SIDEBAR_CLOSED);
        sidebar.classList.add(CSS_CLASSES.SIDEBAR_OPEN);
        sidebarOverlay?.classList.add(CSS_CLASSES.OVERLAY_VISIBLE);
        mobileHamburger?.classList.add(CSS_CLASSES.HIDDEN);
        document.body.style.overflow = 'hidden';
        animateDrawer(sidebar, sidebarOverlay, 0, DRAWER_OPEN, () => clearDrawerStyles(sidebar, sidebarOverlay));
        detachDrawerDrag();
        attachDrawerDrag(sidebar, sidebarOverlay);
        setTimeout(() => sidebarClose?.focus(), 100);
    }

    function closeMobileSidebar({ velocity = 0 } = {}) {
        const sidebar = document.getElementById('sidebar');
        if (!sidebar) return;
        const sidebarOverlay = document.getElementById('sidebarOverlay');
        const mobileHamburger = document.getElementById('mobileHamburger');

        if (!drawer.anim || drawer.anim.done) setDrawerX(sidebar, sidebarOverlay, drawer.x);
        detachDrawerDrag();
        state.isMobileSidebarOpen = false;
        sidebar.classList.remove(CSS_CLASSES.SIDEBAR_OPEN);
        sidebar.classList.add(CSS_CLASSES.SIDEBAR_CLOSED);
        mobileHamburger?.classList.remove(CSS_CLASSES.HIDDEN);
        document.body.style.overflow = '';
        animateDrawer(sidebar, sidebarOverlay, -sidebar.offsetWidth, { ...DRAWER_CLOSE, velocity }, () => {
            sidebarOverlay?.classList.remove(CSS_CLASSES.OVERLAY_VISIBLE);
            clearDrawerStyles(sidebar, sidebarOverlay);
        });
        // Return focus to the hamburger so keyboard users don't lose their position
        setTimeout(() => mobileHamburger?.focus(), 0);
    }

    function toggleSidebarCollapse() {
        const sidebar = document.getElementById('sidebar');
        if (!sidebar) return;
        state.isSidebarCollapsed = !state.isSidebarCollapsed;
        sidebar.classList.toggle(CSS_CLASSES.SIDEBAR_COLLAPSED, state.isSidebarCollapsed);
        saveSidebarState(state.isSidebarCollapsed);
    }

    function initializeSidebarState() {
        const sidebar = document.getElementById('sidebar');
        if (!sidebar) return;
        const mobileHamburger = document.getElementById('mobileHamburger');
        const sidebarOverlay = document.getElementById('sidebarOverlay');

        drawer.anim?.stop();
        detachDrawerDrag();
        clearDrawerStyles(sidebar, sidebarOverlay);
        state.isMobileSidebarOpen = false;

        if (isMobile()) {
            sidebar.classList.add(CSS_CLASSES.SIDEBAR_CLOSED);
            sidebar.classList.remove(CSS_CLASSES.SIDEBAR_OPEN, CSS_CLASSES.SIDEBAR_COLLAPSED);
            mobileHamburger?.classList.remove(CSS_CLASSES.HIDDEN);
        } else {
            sidebar.classList.remove(CSS_CLASSES.SIDEBAR_CLOSED, CSS_CLASSES.SIDEBAR_OPEN);
            mobileHamburger?.classList.add(CSS_CLASSES.HIDDEN);
            sidebar.classList.toggle(CSS_CLASSES.SIDEBAR_COLLAPSED, state.isSidebarCollapsed);
        }
        sidebarOverlay?.classList.remove(CSS_CLASSES.OVERLAY_VISIBLE);
        document.body.style.overflow = '';
    }

    function setupServiceNavigation() {
        document.addEventListener('click', (event) => {
            const serviceLink = event.target.closest('.service-link');
            if (!serviceLink) return;

            const serviceItem = serviceLink.closest('.service-item');
            if (serviceItem) {
                serviceItem.style.opacity = '0.6';
                serviceItem.style.pointerEvents = 'none';
            }

            const serviceName = serviceLink.querySelector('.service-name')?.textContent;
            if (serviceName) {
                window.ServiceMonitorNotifications?.announceStatus(`Loading ${serviceName}...`);
            }
        });
    }

    function setupButtonLoadingStates() {
        document.querySelectorAll('form').forEach((form) => {
            form.addEventListener('submit', function onSubmit() {
                const btn = this.querySelector('button[type="submit"]');
                if (!btn) return;
                btn.disabled = true;
                btn.classList.add('btn--loading');
                const loadingText = btn.dataset.loadingText;
                if (loadingText) {
                    btn.dataset.originalText = btn.textContent;
                    btn.textContent = loadingText;
                }
            });
        });
    }

    function setupEventListeners() {
        document.getElementById('sidebarToggle')?.addEventListener('click', (event) => {
            event.stopPropagation();
            if (isMobile()) {
                openMobileSidebar();
            } else {
                toggleSidebarCollapse();
            }
        });

        document.getElementById('sidebarClose')?.addEventListener('click', () => closeMobileSidebar());
        document.getElementById('mobileHamburger')?.addEventListener('click', openMobileSidebar);
        document.getElementById('sidebarOverlay')?.addEventListener('click', () => closeMobileSidebar());

        document.addEventListener('click', (event) => {
            if (!isMobile() || !state.isMobileSidebarOpen) return;
            const sidebar = document.getElementById('sidebar');
            const sidebarToggle = document.getElementById('sidebarToggle');
            const mobileHamburger = document.getElementById('mobileHamburger');
            const clickedInsideSidebar = sidebar?.contains(event.target);
            const clickedToggle = sidebarToggle?.contains(event.target);
            const clickedHamburger = mobileHamburger?.contains(event.target);
            if (!clickedInsideSidebar && !clickedToggle && !clickedHamburger) {
                closeMobileSidebar();
            }
        });

        let resizeTimeout;
        window.addEventListener('resize', () => {
            clearTimeout(resizeTimeout);
            resizeTimeout = setTimeout(initializeSidebarState, 150);
        });

        document.addEventListener('keydown', (event) => {
            if (event.key === 'Escape' && state.isMobileSidebarOpen) {
                closeMobileSidebar();
            }
        });
    }

    function init() {
        initializeSidebarState();
        setupEventListeners();
        setupButtonLoadingStates();
        setupServiceNavigation();
    }

    window.ServiceMonitorUiShell = {
        init,
    };
})();
