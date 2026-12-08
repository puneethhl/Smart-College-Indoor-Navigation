/**
 * static/js/map.js — Interactive 2D SVG Map Viewer
 * Smart College Indoor Navigation System
 *
 * Responsibilities:
 *   1. Dynamic inline SVG floor plan loading and DOM injection (original SVG untouched).
 *   2. Automatic Fit-to-Screen on load, floor switch, and window resize.
 *   3. Controlled 2D Pan and Zoom (drag pan, Ctrl+wheel zoom, 2-finger touch pinch, + / - / Reset buttons;
 *      cursor movement/hover and plain scrolling NEVER trigger accidental zoom).
 *   4. Synchronized SVG room & route overlay layer (#map-overlay-layer).
 *   5. Zero external frameworks (100% Vanilla JS).
 */

'use strict';

class CampusMapViewer {
  /**
   * @param {HTMLElement} container - DOM element hosting the map viewport
   * @param {Object} [options]
   */
  constructor(container, options = {}) {
    if (!container) {
      throw new Error('CampusMapViewer requires a valid container element.');
    }

    this.container = container;
    this.options = Object.assign({
      minScale: 0.4,
      maxScale: 6.0,
      zoomStep: 1.25,
      defaultScale: 1.0,
      fitPadding: 22,
      onRoomSelect: null,
      onFacilitySelect: null,
    }, options);

    // Transformation state
    this.scale = this.options.defaultScale;
    this.fitScale = 1.0;
    this.panX = 0;
    this.panY = 0;
    this.isUserZoomed = false;
    this.contentBounds = null;
    this.viewBoxBounds = { x: 0, y: 0, width: 1120, height: 790 };

    // Pointer / touch drag & pinch state
    this.isDragging = false;
    this.dragPointerId = null;
    this.dragStartClientX = 0;
    this.dragStartClientY = 0;
    this.dragStartPanX = 0;
    this.dragStartPanY = 0;
    this.hasMoved = false;
    this.activeTouchPointers = new Map();
    this.lastPinchDist = null;

    // Data cache
    this.currentFloorId = null;
    this.roomsBySvgId = new Map();
    this.roomsById = new Map();
    this.facilitiesBySvgId = new Map();
    this.facilitiesList = [];
    this.showFacilities = true;
    this.selectedElementId = null;
    this.activeRouteData = null;

    // DOM references
    this.svgElement = null;
    this.transformGroup = null;
    this.originalLayer = null;
    this.overlayLayer = null;
    this.roomsOverlayGroup = null;
    this.labelsOverlayGroup = null;
    this.facilitiesOverlayGroup = null;
    this.routeOverlayGroup = null;
    this.tooltipEl = null;
    this.zoomHintEl = null;
    this._zoomHintTimer = null;
    this._resizeObserver = null;

    this._initViewer();
  }

  /**
   * Set up base viewer structure, tooltip, zoom hint, resize observer, and event listeners.
   */
  _initViewer() {
    this.container.classList.add('map-viewport-ready');
    this.container.style.position = 'relative';
    this.container.style.overflow = 'hidden';
    this.container.style.userSelect = 'none';
    // Allow vertical page scroll when using one finger/wheel unless dragging inside map;
    // pointer events handle deliberate map drag & 2-finger pinch cleanly.
    this.container.style.touchAction = 'none';
    this.container.style.cursor = 'grab';

    // Floating room/facility tooltip
    this.tooltipEl = document.createElement('div');
    this.tooltipEl.className = 'map-tooltip';
    this.container.appendChild(this.tooltipEl);

    // Subtle hint shown only if user scrolls mouse wheel without Ctrl
    this.zoomHintEl = document.createElement('div');
    this.zoomHintEl.className = 'map-zoom-hint';
    this.zoomHintEl.textContent = 'Hold Ctrl + scroll (or use + / − buttons) to zoom map';
    this.container.appendChild(this.zoomHintEl);

    this._bindPointerAndTouchEvents();
    this._bindControlledWheelZoom();
    this._bindResizeAutoFit();
  }

  /**
   * Automatically maintain map fit on window / container resize.
   */
  _bindResizeAutoFit() {
    const onResize = () => {
      if (!this.svgElement || !this.transformGroup) return;
      if (!this.isUserZoomed) {
        this.fitToScreen();
      } else {
        this._clampPan();
        this._applyTransform();
      }
    };

    if (typeof ResizeObserver !== 'undefined') {
      this._resizeObserver = new ResizeObserver(() => onResize());
      this._resizeObserver.observe(this.container);
    } else {
      window.addEventListener('resize', onResize);
    }
  }

  /**
   * Bind drag-to-pan (mouse/single touch) and 2-finger touch pinch-to-zoom.
   * Moving or hovering the cursor NEVER triggers zoom.
   */
  _bindPointerAndTouchEvents() {
    this.container.addEventListener('pointerdown', (e) => {
      if (e.pointerType === 'mouse' && e.button !== 0) return;

      if (e.pointerType === 'touch') {
        this.activeTouchPointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
        if (this.activeTouchPointers.size === 2) {
          // Switch from 1-finger drag to 2-finger pinch
          this.isDragging = false;
          this.hasMoved = true;
          const pts = Array.from(this.activeTouchPointers.values());
          this.lastPinchDist = Math.hypot(pts[1].x - pts[0].x, pts[1].y - pts[0].y);
          return;
        }
      }

      this.isDragging = true;
      this.dragPointerId = e.pointerId;
      this.hasMoved = false;
      this.dragStartClientX = e.clientX;
      this.dragStartClientY = e.clientY;
      this.dragStartPanX = this.panX;
      this.dragStartPanY = this.panY;
      this.container.style.cursor = 'grabbing';
      try {
        this.container.setPointerCapture(e.pointerId);
      } catch (_) {}
    });

    this.container.addEventListener('pointermove', (e) => {
      // Handle 2-finger touch pinch-to-zoom
      if (e.pointerType === 'touch' && this.activeTouchPointers.has(e.pointerId)) {
        this.activeTouchPointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
        if (this.activeTouchPointers.size === 2) {
          const pts = Array.from(this.activeTouchPointers.values());
          const dist = Math.hypot(pts[1].x - pts[0].x, pts[1].y - pts[0].y);
          if (this.lastPinchDist && this.lastPinchDist > 8 && dist > 8) {
            const midClientX = (pts[0].x + pts[1].x) / 2;
            const midClientY = (pts[0].y + pts[1].y) / 2;
            const svgPt = this._outerSvgCoordsFromClient(midClientX, midClientY);
            const delta = dist / this.lastPinchDist;
            this.isUserZoomed = true;
            this._zoomAtOuterPoint(delta, svgPt.x, svgPt.y);
          }
          this.lastPinchDist = dist;
          return;
        }
      }

      // Hovering / moving cursor without dragging NEVER zooms or pans
      if (!this.isDragging || e.pointerId !== this.dragPointerId) {
        this._updateTooltipPosition(e);
        return;
      }

      const dxClient = e.clientX - this.dragStartClientX;
      const dyClient = e.clientY - this.dragStartClientY;

      if (Math.abs(dxClient) > 3 || Math.abs(dyClient) > 3) {
        this.hasMoved = true;
      }

      const unitsPerPx = this._getOuterSvgUnitsPerPixel();
      this.panX = this.dragStartPanX + dxClient * unitsPerPx;
      this.panY = this.dragStartPanY + dyClient * unitsPerPx;
      this._clampPan();
      this._applyTransform();
    });

    const endPointer = (e) => {
      if (e.pointerType === 'touch') {
        this.activeTouchPointers.delete(e.pointerId);
        if (this.activeTouchPointers.size < 2) {
          this.lastPinchDist = null;
        }
      }

      if (this.isDragging && e.pointerId === this.dragPointerId) {
        this.isDragging = false;
        this.dragPointerId = null;
        this.container.style.cursor = 'grab';
        try {
          this.container.releasePointerCapture(e.pointerId);
        } catch (_) {}
      }
    };

    this.container.addEventListener('pointerup', endPointer);
    this.container.addEventListener('pointercancel', endPointer);
  }

  /**
   * Bind intentional Ctrl + wheel zoom (also handles trackpad pinch in Chromium/Firefox).
   * Plain mouse wheel / two-finger scroll NEVER zooms accidentally and allows normal page scroll.
   */
  _bindControlledWheelZoom() {
    this.container.addEventListener('wheel', (e) => {
      if (!(e.ctrlKey || e.metaKey)) {
        // Do NOT hijack normal page scrolling; show a subtle non-blocking hint
        this._showZoomHint();
        return;
      }

      e.preventDefault();
      const clampedDeltaY = Math.max(-120, Math.min(120, e.deltaY));
      const factor = Math.pow(0.996, clampedDeltaY);
      const outerPt = this._outerSvgCoordsFromClient(e.clientX, e.clientY);
      this.isUserZoomed = true;
      this._zoomAtOuterPoint(factor, outerPt.x, outerPt.y);
    }, { passive: false });
  }

  _showZoomHint() {
    if (!this.zoomHintEl) return;
    this.zoomHintEl.classList.add('is-visible');
    clearTimeout(this._zoomHintTimer);
    this._zoomHintTimer = setTimeout(() => {
      if (this.zoomHintEl) this.zoomHintEl.classList.remove('is-visible');
    }, 1600);
  }

  /**
   * Compute outer <svg> user units per screen pixel (independent of inner transformGroup).
   */
  _getOuterSvgUnitsPerPixel() {
    if (!this.svgElement) return 1;
    const rect = this.container.getBoundingClientRect();
    const vb = this.viewBoxBounds;
    if (!rect.width || !rect.height || !vb.width || !vb.height) return 1;
    const pxPerUnit = Math.min(rect.width / vb.width, rect.height / vb.height);
    return pxPerUnit > 0 ? (1 / pxPerUnit) : 1;
  }

  /**
   * Convert client (screen) coordinates into outer <svg> viewBox coordinates
   * (the coordinate space in which panX, panY, and scale are defined).
   */
  _outerSvgCoordsFromClient(clientX, clientY) {
    if (!this.svgElement) return { x: 0, y: 0 };
    try {
      const pt = this.svgElement.createSVGPoint();
      pt.x = clientX;
      pt.y = clientY;
      const ctm = this.svgElement.getScreenCTM();
      if (ctm) {
        const svgPt = pt.matrixTransform(ctm.inverse());
        return { x: svgPt.x, y: svgPt.y };
      }
    } catch (_) {}
    const rect = this.container.getBoundingClientRect();
    const vb = this.viewBoxBounds;
    const unitsPerPx = this._getOuterSvgUnitsPerPixel();
    return {
      x: vb.x + vb.width / 2 + (clientX - (rect.left + rect.width / 2)) * unitsPerPx,
      y: vb.y + vb.height / 2 + (clientY - (rect.top + rect.height / 2)) * unitsPerPx,
    };
  }

  /**
   * Zoom smoothly around a point `(outerX, outerY)` in outer <svg> user coordinates.
   */
  _zoomAtOuterPoint(factor, outerX, outerY) {
    const oldScale = this.scale;
    const minAllowed = Math.min(this.options.minScale, this.fitScale * 0.75);
    const maxAllowed = Math.max(this.options.maxScale, this.fitScale * 5.0);
    const newScale = Math.max(minAllowed, Math.min(maxAllowed, oldScale * factor));
    if (Math.abs(newScale - oldScale) < 1e-6) return;

    // Keep the underlying map point at (outerX, outerY) stationary
    const ratio = newScale / oldScale;
    this.panX = outerX - (outerX - this.panX) * ratio;
    this.panY = outerY - (outerY - this.panY) * ratio;
    this.scale = newScale;

    this._clampPan();
    this._applyTransform();
  }

  /**
   * Prevent panning the map completely outside the visible viewport.
   */
  _clampPan() {
    if (!this.svgElement || !this.contentBounds) return;
    const rect = this.container.getBoundingClientRect();
    if (!rect.width || !rect.height) return;

    const vb = this.viewBoxBounds;
    const unitsPerPx = this._getOuterSvgUnitsPerPixel();
    const visW = rect.width * unitsPerPx;
    const visH = rect.height * unitsPerPx;
    const visCenterX = vb.x + vb.width / 2;
    const visCenterY = vb.y + vb.height / 2;
    const visLeft = visCenterX - visW / 2;
    const visRight = visCenterX + visW / 2;
    const visTop = visCenterY - visH / 2;
    const visBottom = visCenterY + visH / 2;

    const b = this.contentBounds;
    const scaledW = b.width * this.scale;
    const scaledH = b.height * this.scale;

    // Keep at least 25% of viewport or 120 units of the map visible inside the container
    const marginX = Math.min(visW * 0.35, scaledW * 0.5);
    const marginY = Math.min(visH * 0.35, scaledH * 0.5);

    const minPanX = (visLeft + marginX) - (b.x + b.width) * this.scale;
    const maxPanX = (visRight - marginX) - b.x * this.scale;
    const minPanY = (visTop + marginY) - (b.y + b.height) * this.scale;
    const maxPanY = (visBottom - marginY) - b.y * this.scale;

    if (minPanX <= maxPanX) {
      this.panX = Math.max(minPanX, Math.min(maxPanX, this.panX));
    }
    if (minPanY <= maxPanY) {
      this.panY = Math.max(minPanY, Math.min(maxPanY, this.panY));
    }
  }

  /**
   * Automatically fit and center the entire floor map inside the container
   * while maintaining exact aspect ratio and zero cropping.
   */
  fitToScreen() {
    if (!this.svgElement || !this.transformGroup) return;

    // Measure actual bounding box of original floor content once in untransformed coordinates
    if (!this.contentBounds && this.originalLayer) {
      try {
        const bbox = this.originalLayer.getBBox();
        if (bbox && bbox.width > 10 && bbox.height > 10) {
          this.contentBounds = {
            x: bbox.x,
            y: bbox.y,
            width: bbox.width,
            height: bbox.height,
          };
        }
      } catch (_) {}
    }
    if (!this.contentBounds) {
      this.contentBounds = Object.assign({}, this.viewBoxBounds);
    }

    const rect = this.container.getBoundingClientRect();
    const vb = this.viewBoxBounds;
    if (!rect.width || !rect.height) {
      this.scale = 1.0;
      this.fitScale = 1.0;
      this.panX = 0;
      this.panY = 0;
      this.isUserZoomed = false;
      this._applyTransform();
      return;
    }

    const pad = this.options.fitPadding;
    const contentW = this.contentBounds.width + pad * 2;
    const contentH = this.contentBounds.height + pad * 2;
    const contentCenterX = this.contentBounds.x + this.contentBounds.width / 2;
    const contentCenterY = this.contentBounds.y + this.contentBounds.height / 2;

    const unitsPerPx = this._getOuterSvgUnitsPerPixel();
    const visibleUserW = rect.width * unitsPerPx;
    const visibleUserH = rect.height * unitsPerPx;

    const fitScale = Math.min(visibleUserW / contentW, visibleUserH / contentH);
    const visCenterX = vb.x + vb.width / 2;
    const visCenterY = vb.y + vb.height / 2;

    this.fitScale = fitScale;
    this.scale = fitScale;
    this.panX = visCenterX - contentCenterX * fitScale;
    this.panY = visCenterY - contentCenterY * fitScale;
    this.isUserZoomed = false;

    this._applyTransform();
  }

  /**
   * Apply current pan & scale to the unified SVG transform group (keeping map & overlays aligned).
   */
  _applyTransform() {
    if (!this.transformGroup) return;
    this.transformGroup.setAttribute(
      'transform',
      `translate(${this.panX}, ${this.panY}) scale(${this.scale})`
    );
  }

  /**
   * Load an SVG floor map from a URL or endpoint and inject it inline.
   *
   * @param {number} floorId
   * @param {string} [mapUrl]
   * @returns {Promise<boolean>}
   */
  async loadFloorMap(floorId, mapUrl) {
    this.currentFloorId = floorId;
    this.selectedElementId = null;
    this.contentBounds = null;
    this._hideTooltip();

    if (!mapUrl) {
      this.renderEmptyState(
        'No map file assigned to this floor yet.<br><small class="text-muted">Upload an SVG blueprint in the administration section to display this floor map.</small>'
      );
      return false;
    }

    this._showLoadingState();

    try {
      const response = await fetch(mapUrl);

      if (!response.ok) {
        if (response.status === 404) {
          this.renderEmptyState(
            'Floor map asset awaiting upload.<br><small class="text-muted">The SVG map file for this floor has not been placed on the server yet.</small>'
          );
          return false;
        }
        throw new Error(`HTTP ${response.status} while fetching floor map.`);
      }

      const svgText = await response.text();
      this._injectSvg(svgText);
      return true;
    } catch (err) {
      console.warn('[CampusMapViewer] Error loading floor map:', err);
      this.renderEmptyState(
        'Unable to load floor map.<br><small class="text-muted">Please check the server connection or upload a verified SVG map.</small>'
      );
      return false;
    }
  }

  /**
   * Parse SVG string and inject it into the viewport wrapped in a unified transform group.
   */
  _injectSvg(svgText) {
    this.container.innerHTML = '';
    this.container.appendChild(this.tooltipEl);
    if (this.zoomHintEl) this.container.appendChild(this.zoomHintEl);

    const parser = new DOMParser();
    const doc = parser.parseFromString(svgText, 'image/svg+xml');
    const importedSvg = doc.documentElement;

    if (importedSvg.nodeName.toLowerCase() !== 'svg') {
      this.renderEmptyState('Invalid vector map format. Please provide a standard 2D SVG file.');
      return;
    }

    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('width', '100%');
    svg.setAttribute('height', '100%');
    svg.setAttribute('preserveAspectRatio', 'xMidYMid meet');
    svg.setAttribute('class', 'campus-svg-canvas');
    svg.style.display = 'block';
    svg.style.overflow = 'visible';

    let vbStr = importedSvg.getAttribute('viewBox');
    if (!vbStr && importedSvg.getAttribute('width') && importedSvg.getAttribute('height')) {
      vbStr = `0 0 ${parseFloat(importedSvg.getAttribute('width'))} ${parseFloat(importedSvg.getAttribute('height'))}`;
    }
    if (vbStr) {
      svg.setAttribute('viewBox', vbStr);
      const parts = vbStr.trim().split(/[\s,]+/).map(Number);
      if (parts.length === 4 && parts.every(n => !Number.isNaN(n))) {
        this.viewBoxBounds = { x: parts[0], y: parts[1], width: parts[2], height: parts[3] };
      }
    } else {
      svg.setAttribute('viewBox', '0 0 1120 790');
      this.viewBoxBounds = { x: 0, y: 0, width: 1120, height: 790 };
    }

    // Unified transform group ensures #original-svg-content and #map-overlay-layer stay 100% aligned
    const group = document.createElementNS('http://www.w3.org/2000/svg', 'g');
    group.setAttribute('id', 'map-viewport-transform');

    // Original SVG layer (kept pixel-for-pixel unmodified; preserve root presentation attrs)
    const originalLayer = document.createElementNS('http://www.w3.org/2000/svg', 'g');
    originalLayer.setAttribute('id', 'original-svg-content');
    ['fill', 'font-family', 'font-size'].forEach((attr) => {
      const val = importedSvg.getAttribute(attr);
      if (val) originalLayer.setAttribute(attr, val);
    });
    if (!originalLayer.getAttribute('fill')) {
      originalLayer.setAttribute('fill', '#FFFFFF');
    }
    while (importedSvg.firstChild) {
      originalLayer.appendChild(importedSvg.firstChild);
    }
    group.appendChild(originalLayer);

    // Separate non-destructive SVG Overlay Layer (synchronized inside same transform group)
    const overlayLayer = document.createElementNS('http://www.w3.org/2000/svg', 'g');
    overlayLayer.setAttribute('id', 'map-overlay-layer');

    const roomsOverlay = document.createElementNS('http://www.w3.org/2000/svg', 'g');
    roomsOverlay.setAttribute('id', 'overlay-rooms-layer');
    overlayLayer.appendChild(roomsOverlay);

    const labelsOverlay = document.createElementNS('http://www.w3.org/2000/svg', 'g');
    labelsOverlay.setAttribute('id', 'overlay-labels-layer');
    overlayLayer.appendChild(labelsOverlay);

    const facilitiesOverlay = document.createElementNS('http://www.w3.org/2000/svg', 'g');
    facilitiesOverlay.setAttribute('id', 'overlay-facilities-layer');
    overlayLayer.appendChild(facilitiesOverlay);

    const routeOverlay = document.createElementNS('http://www.w3.org/2000/svg', 'g');
    routeOverlay.setAttribute('id', 'overlay-route-layer');
    overlayLayer.appendChild(routeOverlay);

    group.appendChild(overlayLayer);
    svg.appendChild(group);
    this.container.appendChild(svg);

    this.svgElement = svg;
    this.transformGroup = group;
    this.originalLayer = originalLayer;
    this.overlayLayer = overlayLayer;
    this.roomsOverlayGroup = roomsOverlay;
    this.labelsOverlayGroup = labelsOverlay;
    this.facilitiesOverlayGroup = facilitiesOverlay;
    this.routeOverlayGroup = routeOverlay;
    this.contentBounds = null;

    // Fit full floor map cleanly into container
    this.fitToScreen();

    // Attach interactivity to any native SVG IDs if present
    this._attachElementInteractivity();

    // Re-render room, facility, and active route overlays if already available
    if (this.roomsById.size > 0) {
      this.renderRoomOverlays(Array.from(this.roomsById.values()));
    }
    if (this.facilitiesList.length > 0) {
      this.renderFacilityOverlays(this.facilitiesList);
    }
    if (this.activeRouteData) {
      this.renderRouteOverlay(this.activeRouteData, this.currentFloorId);
    }
  }

  /**
   * Scan SVG for elements with IDs and attach hover/click listeners.
   */
  _attachElementInteractivity() {
    if (!this.transformGroup) return;

    const candidates = this.transformGroup.querySelectorAll(
      '#original-svg-content path[id], #original-svg-content polygon[id], #original-svg-content rect[id], #original-svg-content circle[id], #original-svg-content circle[data-room-id], #original-svg-content g[id]'
    );

    candidates.forEach((el) => {
      const id = el.getAttribute('data-room-id') || el.getAttribute('id');
      if (!id || id === 'map-viewport-transform' || id.startsWith('layer_') || id.startsWith('grid_')) {
        return;
      }

      el.classList.add('svg-room');

      el.addEventListener('click', (e) => {
        if (this.hasMoved) return;
        e.stopPropagation();
        this.selectRoom(id);
      });

      el.addEventListener('mouseenter', () => {
        this._showTooltipForElement(el, id);
      });

      el.addEventListener('mouseleave', () => {
        this._hideTooltip();
      });
    });
  }

  /**
   * Register room data array for rich tooltip info and overlay hitboxes.
   * @param {Array<Object>} rooms
   */
  setRooms(rooms) {
    this.roomsBySvgId.clear();
    this.roomsById.clear();
    if (!Array.isArray(rooms)) return;

    for (const r of rooms) {
      this.roomsById.set(r.id, r);
      if (r.svg_element_id) {
        this.roomsBySvgId.set(r.svg_element_id, r);
      }
      if (r.room_number) {
        this.roomsBySvgId.set(r.room_number, r);
      }
      this.roomsBySvgId.set(`room-id-${r.id}`, r);
    }

    this.renderRoomOverlays(rooms);
  }

  /**
   * Render non-destructive clickable overlay hitboxes for DB-mapped room doors.
   * @param {Array<Object>} rooms
   */
  renderRoomOverlays(rooms) {
    if (!this.roomsOverlayGroup) return;
    this.roomsOverlayGroup.innerHTML = '';
    if (!Array.isArray(rooms)) return;

    const svgNS = 'http://www.w3.org/2000/svg';
    for (const room of rooms) {
      const doors = Array.isArray(room.doors) && room.doors.length > 0
        ? room.doors
        : (room.x_coord != null && room.y_coord != null
            ? [{ x: room.x_coord, y: room.y_coord, angle: 0 }]
            : []);

      const keyId = room.svg_element_id || `room-id-${room.id}`;
      const isRestricted = Boolean(room.is_restricted);

      doors.forEach((door) => {
        const hitbox = document.createElementNS(svgNS, 'rect');
        hitbox.setAttribute('x', '-20');
        hitbox.setAttribute('y', '-15');
        hitbox.setAttribute('width', '40');
        hitbox.setAttribute('height', '30');
        hitbox.setAttribute('rx', '4');
        hitbox.setAttribute('transform', `translate(${door.x}, ${door.y}) rotate(${door.angle || 0})`);
        hitbox.setAttribute('class', isRestricted ? 'svg-door-hitbox svg-door-hitbox--restricted' : 'svg-door-hitbox');
        hitbox.setAttribute('data-room-id', keyId);
        hitbox.setAttribute('data-db-room-id', String(room.id));
        if (isRestricted) {
          hitbox.setAttribute('data-restricted', 'true');
        }
        hitbox.setAttribute('tabindex', '0');
        hitbox.setAttribute('role', 'button');
        hitbox.setAttribute('aria-label', `${room.room_number} - ${room.room_name}${isRestricted ? ' (Restricted Area)' : ''}`);

        hitbox.addEventListener('click', (e) => {
          if (this.hasMoved) return;
          e.stopPropagation();
          this.selectRoom(keyId);
        });

        hitbox.addEventListener('keydown', (e) => {
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            this.selectRoom(keyId);
          }
        });

        hitbox.addEventListener('mouseenter', () => {
          this._showTooltipForElement(hitbox, keyId);
        });

        hitbox.addEventListener('mouseleave', () => {
          this._hideTooltip();
        });

        this.roomsOverlayGroup.appendChild(hitbox);
      });
    }

    if (this.selectedElementId) {
      const activeEls = this.roomsOverlayGroup.querySelectorAll(`[data-room-id="${CSS.escape(this.selectedElementId)}"]`);
      activeEls.forEach(el => el.classList.add('svg-room--active'));
    }

    this._renderUpdatedRoomLabelOverlays(rooms);
  }

  /**
   * Render non-destructive map-label overlays in #overlay-labels-layer for rooms
   * whose display names were updated in SQLite or whose original SVG text sat
   * between two rooms / detached from its room box. Never modifies SVG files on disk.
   */
  _renderUpdatedRoomLabelOverlays(rooms) {
    if (!this.labelsOverlayGroup) return;
    this.labelsOverlayGroup.innerHTML = '';
    if (!Array.isArray(rooms)) return;

    const svgNS = 'http://www.w3.org/2000/svg';
    const norm = (s) => (s || '').toLowerCase().replace(/\s+/g, '');

    // Per-room individual label boxes (ONE BOX = ONE ROOM = ONE ROOM NAME)
    const labelPlacements = {
      'room-coe-mech': {
        x: 318, y: 49, anchor: 'middle', fontSize: 10.5, lineHeight: 12.5,
        lines: ['Centre of', 'Excellence', '(Mech)'],
        hideOriginal: (txt, x, y) => norm(txt) === 'centreofexcellence(mech)',
      },
      'room-admin-office': {
        x: 666.9, y: 66, anchor: 'middle', fontSize: 10.8, lineHeight: 13,
        lines: ['Administrative', 'Office'],
        hideOriginal: (txt, x, y) => norm(txt) === 'administrativeoffice',
      },
      'room-somalocha': {
        x: 920, y: 128, anchor: 'start', fontSize: 11, lineHeight: 13,
        lines: ['Samalochana', 'Sambagana'],
        hideOriginal: (txt, x, y) => norm(txt) === 'somalochaoffice',
      },
      'room-110-east': {
        x: 980, y: 502, anchor: 'start', fontSize: 10.5, lineHeight: 12.5,
        lines: ['110', 'Account Section'],
        hideOriginal: (txt, x, y) => norm(txt) === '110' && x >= 960 && y < 530,
      },
      'room-111': {
        x: 980, y: 545, anchor: 'start', fontSize: 10.2, lineHeight: 12.2,
        lines: ['111 — Admission/', 'Scholorship Section'],
        hideOriginal: (txt, x, y) => norm(txt) === '111' && x >= 960,
      },
      'room-humanities': {
        x: 842, y: 740, anchor: 'middle', fontSize: 10.5, lineHeight: 12.5,
        lines: ['Department of', 'Humanities'],
        hideOriginal: (txt, x, y) => norm(txt) === 'departmentofhumanities',
      },
      'room-research-centre': {
        x: 980, y: 410, anchor: 'start', fontSize: 10.5, lineHeight: 12.5,
        lines: ['Research Centre'],
        hideOriginal: (txt, x, y) => (norm(txt) === 'research' || norm(txt) === 'centre') && x > 1000,
      },
    };

    const origTexts = this.originalLayer
      ? Array.from(this.originalLayer.querySelectorAll('text'))
      : [];

    for (const room of rooms) {
      const spec = labelPlacements[room.svg_element_id];
      if (!spec) continue;

      // Hide only the specific outdated/misplaced in-memory SVG <text> node for this room
      if (typeof spec.hideOriginal === 'function') {
        for (const el of origTexts) {
          const tx = parseFloat(el.getAttribute('x') || '0');
          const ty = parseFloat(el.getAttribute('y') || '0');
          if (spec.hideOriginal(el.textContent, tx, ty)) {
            el.style.display = 'none';
          }
        }
      }

      const g = document.createElementNS(svgNS, 'g');
      g.setAttribute('class', 'svg-label-override');
      g.setAttribute('data-room-label', room.svg_element_id);
      g.setAttribute('pointer-events', 'none');

      const fontSize = spec.fontSize || 11;
      const lineHeight = spec.lineHeight || 13;

      const bg = document.createElementNS(svgNS, 'rect');
      bg.setAttribute('rx', '4');
      bg.setAttribute('fill', '#1A1724');
      bg.setAttribute('stroke', '#8B5CF6');
      bg.setAttribute('stroke-width', '1');
      bg.setAttribute('opacity', '0.98');
      g.appendChild(bg);

      const txt = document.createElementNS(svgNS, 'text');
      txt.setAttribute('x', String(spec.x));
      txt.setAttribute('y', String(spec.y));
      txt.setAttribute('text-anchor', spec.anchor);
      txt.setAttribute('fill', '#F3F0F8');
      txt.setAttribute('font-size', String(fontSize));
      txt.setAttribute('font-weight', '700');

      spec.lines.forEach((line, idx) => {
        const ts = document.createElementNS(svgNS, 'tspan');
        ts.setAttribute('x', String(spec.x));
        ts.setAttribute('dy', idx === 0 ? '0' : String(lineHeight));
        ts.textContent = line;
        txt.appendChild(ts);
      });

      g.appendChild(txt);
      this.labelsOverlayGroup.appendChild(g);

      // Fit background box tightly around measured text bounds (strictly inside viewBox)
      const padX = 6;
      const padY = 4;
      let boxX, boxY, boxW, boxH;
      try {
        const bb = txt.getBBox();
        if (bb && bb.width > 0 && bb.height > 0) {
          boxX = bb.x - padX;
          boxY = bb.y - padY;
          boxW = bb.width + padX * 2;
          boxH = bb.height + padY * 2;
        }
      } catch (_) {
        // Fallback below
      }
      if (!boxW) {
        const maxChars = Math.max(...spec.lines.map(l => l.length));
        boxW = Math.max(72, maxChars * (fontSize * 0.6) + padX * 2);
        boxH = spec.lines.length * lineHeight + padY * 2;
        boxX = spec.anchor === 'middle' ? spec.x - boxW / 2 : spec.x - padX;
        boxY = spec.y - fontSize - padY + 2;
      }

      bg.setAttribute('x', boxX.toFixed(1));
      bg.setAttribute('y', boxY.toFixed(1));
      bg.setAttribute('width', boxW.toFixed(1));
      bg.setAttribute('height', boxH.toFixed(1));
    }
  }

  /**
   * Render ONLY the active selected route polyline, turn points, start/end markers,
   * and staircase transition indicators inside #overlay-route-layer.
   *
   * @param {Object|null} routeData - Single selected route object
   * @param {number} floorId - Currently displayed floor ID
   */
  renderRouteOverlay(routeData, floorId) {
    this.activeRouteData = routeData;
    if (!this.routeOverlayGroup) return;
    this.routeOverlayGroup.innerHTML = '';
    if (!routeData || !Array.isArray(routeData.nodes)) return;

    const svgNS = 'http://www.w3.org/2000/svg';
    const nodes = routeData.nodes;
    const edges = Array.isArray(routeData.edges) ? routeData.edges : [];
    const transitions = Array.isArray(routeData.floor_transitions) ? routeData.floor_transitions : [];

    const nodeById = new Map(nodes.map(n => [n.id, n]));

    // 1. Draw walkable edges belonging to the current floor with directional arrows
    const floorEdges = edges.filter(
      edge => edge.edge_type !== 'staircase'
        && edge.from_floor_id === edge.to_floor_id
        && Number(edge.from_floor_id) === Number(floorId)
    );
    const totalSegs = Math.max(1, floorEdges.length);
    let segIdx = 0;

    for (const edge of floorEdges) {
      const n1 = nodeById.get(edge.start_node_id);
      const n2 = nodeById.get(edge.end_node_id);
      if (!n1 || !n2) continue;

      const dx = n2.x_coord - n1.x_coord;
      const dy = n2.y_coord - n1.y_coord;
      const segLen = Math.hypot(dx, dy);
      const delayMs = Math.round((segIdx / totalSegs) * 200);
      segIdx += 1;

      const lineCasing = document.createElementNS(svgNS, 'line');
      lineCasing.setAttribute('x1', n1.x_coord);
      lineCasing.setAttribute('y1', n1.y_coord);
      lineCasing.setAttribute('x2', n2.x_coord);
      lineCasing.setAttribute('y2', n2.y_coord);
      lineCasing.setAttribute('class', 'svg-route-segment--casing');
      lineCasing.style.setProperty('--seg-len', String(Math.max(1, Math.ceil(segLen))));
      lineCasing.style.setProperty('--seg-delay', `${delayMs}ms`);
      this.routeOverlayGroup.appendChild(lineCasing);

      const line = document.createElementNS(svgNS, 'line');
      line.setAttribute('x1', n1.x_coord);
      line.setAttribute('y1', n1.y_coord);
      line.setAttribute('x2', n2.x_coord);
      line.setAttribute('y2', n2.y_coord);
      line.setAttribute('class', 'svg-route-segment');
      line.style.setProperty('--seg-len', String(Math.max(1, Math.ceil(segLen))));
      line.style.setProperty('--seg-delay', `${delayMs}ms`);
      this.routeOverlayGroup.appendChild(line);

      // Directional chevron arrow at midpoint for segments >= 35 SVG units
      if (segLen >= 35) {
        const mx = (n1.x_coord + n2.x_coord) / 2;
        const my = (n1.y_coord + n2.y_coord) / 2;
        const angleDeg = (Math.atan2(dy, dx) * 180) / Math.PI;
        const arrow = document.createElementNS(svgNS, 'path');
        arrow.setAttribute('d', 'M -5 -4 L 5 0 L -5 4 z');
        arrow.setAttribute('transform', `translate(${mx}, ${my}) rotate(${angleDeg})`);
        arrow.setAttribute('class', 'svg-route-arrow');
        arrow.style.setProperty('--el-delay', `${delayMs + 80}ms`);
        arrow.setAttribute('fill', '#C4B5FD');
        arrow.setAttribute('stroke', '#272236');
        arrow.setAttribute('stroke-width', '1');
        this.routeOverlayGroup.appendChild(arrow);
      }
    }

    // 2. Draw corridor turning points, START / END markers, and highlight start/end room boxes
    if (this.roomsOverlayGroup) {
      this.roomsOverlayGroup
        .querySelectorAll('.svg-door-hitbox--route-start, .svg-door-hitbox--route-end')
        .forEach(el => {
          el.classList.remove('svg-door-hitbox--route-start', 'svg-door-hitbox--route-end');
        });
    }

    nodes.forEach((n, idx) => {
      if (Number(n.floor_id) !== Number(floorId)) return;

      if (n.node_type === 'corridor_intersection' || n.node_type === 'corridor_waypoint') {
        const dot = document.createElementNS(svgNS, 'circle');
        dot.setAttribute('cx', n.x_coord);
        dot.setAttribute('cy', n.y_coord);
        dot.setAttribute('r', n.node_type === 'corridor_intersection' ? '5' : '3.5');
        dot.setAttribute('class', 'svg-route-turn');
        this.routeOverlayGroup.appendChild(dot);
      }

      if (idx === 0) {
        this._drawOverlayPin(n.x_coord, n.y_coord, 'START', 'svg-marker-start');
        if (n.room_id && this.roomsOverlayGroup) {
          this.roomsOverlayGroup
            .querySelectorAll(`[data-db-room-id="${CSS.escape(String(n.room_id))}"]`)
            .forEach(el => el.classList.add('svg-door-hitbox--route-start'));
        }
      }
      if (idx === nodes.length - 1) {
        this._drawOverlayPin(n.x_coord, n.y_coord, 'END', 'svg-marker-end');
        if (n.room_id && this.roomsOverlayGroup) {
          this.roomsOverlayGroup
            .querySelectorAll(`[data-db-room-id="${CSS.escape(String(n.room_id))}"]`)
            .forEach(el => el.classList.add('svg-door-hitbox--route-end'));
        }
      }
    });

    // 3. Draw staircase transition markers relevant to this floor
    transitions.forEach((tr) => {
      if (Number(tr.from_floor_id) === Number(floorId) && tr.from_x != null) {
        const pulse = document.createElementNS(svgNS, 'circle');
        pulse.setAttribute('cx', tr.from_x);
        pulse.setAttribute('cy', tr.from_y);
        pulse.setAttribute('r', '16');
        pulse.setAttribute('class', 'svg-marker-stair-pulse');
        this.routeOverlayGroup.appendChild(pulse);
        this._drawOverlayPin(tr.from_x, tr.from_y, `STAIRS → ${tr.to_floor_short || 'NEXT'}`, 'svg-marker-stair');
      } else if (Number(tr.to_floor_id) === Number(floorId) && tr.to_x != null) {
        this._drawOverlayPin(tr.to_x, tr.to_y, `ARRIVE STAIRS`, 'svg-marker-stair');
      }
    });
  }

  /**
   * Highlight a specific step/waypoint on the active route overlay.
   */
  highlightRoutePoint(x, y) {
    if (!this.routeOverlayGroup) return;
    const existing = this.routeOverlayGroup.querySelector('#active-step-ring');
    if (existing) existing.remove();
    if (x == null || y == null) return;

    const svgNS = 'http://www.w3.org/2000/svg';
    const ring = document.createElementNS(svgNS, 'circle');
    ring.setAttribute('id', 'active-step-ring');
    ring.setAttribute('cx', x);
    ring.setAttribute('cy', y);
    ring.setAttribute('r', '14');
    ring.setAttribute('fill', 'rgba(167, 139, 250, 0.22)');
    ring.setAttribute('stroke', '#A78BFA');
    ring.setAttribute('stroke-width', '3');
    this.routeOverlayGroup.appendChild(ring);
  }

  _drawOverlayPin(x, y, labelText, cssClass) {
    if (!this.routeOverlayGroup) return;
    const svgNS = 'http://www.w3.org/2000/svg';

    const circle = document.createElementNS(svgNS, 'circle');
    circle.setAttribute('cx', x);
    circle.setAttribute('cy', y);
    circle.setAttribute('r', '9');
    circle.setAttribute('class', cssClass);
    this.routeOverlayGroup.appendChild(circle);

    const g = document.createElementNS(svgNS, 'g');
    g.setAttribute('transform', `translate(${x}, ${y - 16})`);

    const textWidth = Math.max(44, labelText.length * 7 + 12);
    const bg = document.createElementNS(svgNS, 'rect');
    bg.setAttribute('x', -textWidth / 2);
    bg.setAttribute('y', '-15');
    bg.setAttribute('width', textWidth);
    bg.setAttribute('height', '18');
    bg.setAttribute('rx', '4');
    bg.setAttribute('fill', '#1A1724');
    bg.setAttribute('stroke', '#A78BFA');
    bg.setAttribute('stroke-width', '1');
    g.appendChild(bg);

    const txt = document.createElementNS(svgNS, 'text');
    txt.setAttribute('x', '0');
    txt.setAttribute('y', '-3');
    txt.setAttribute('text-anchor', 'middle');
    txt.setAttribute('fill', '#F3F0F8');
    txt.setAttribute('font-size', '10');
    txt.setAttribute('font-weight', '700');
    txt.textContent = labelText;
    g.appendChild(txt);

    this.routeOverlayGroup.appendChild(g);
  }

  clearRouteOverlay() {
    this.activeRouteData = null;
    if (this.routeOverlayGroup) {
      this.routeOverlayGroup.innerHTML = '';
    }
    if (this.roomsOverlayGroup) {
      this.roomsOverlayGroup
        .querySelectorAll('.svg-door-hitbox--route-start, .svg-door-hitbox--route-end')
        .forEach(el => {
          el.classList.remove('svg-door-hitbox--route-start', 'svg-door-hitbox--route-end');
        });
    }
  }

  setFacilities(facilities) {
    this.facilitiesBySvgId.clear();
    this.facilitiesList = Array.isArray(facilities) ? facilities : [];

    for (const f of this.facilitiesList) {
      const keyId = f.svg_element_id || `facility-id-${f.id}`;
      this.facilitiesBySvgId.set(keyId, f);
      this.facilitiesBySvgId.set(`facility-id-${f.id}`, f);
    }

    this.renderFacilityOverlays(this.facilitiesList);
  }

  setShowFacilities(visible) {
    this.showFacilities = Boolean(visible);
    if (this.facilitiesOverlayGroup) {
      this.facilitiesOverlayGroup.style.display = this.showFacilities ? '' : 'none';
    }
  }

  renderFacilityOverlays(facilities) {
    if (!this.facilitiesOverlayGroup) return;
    this.facilitiesOverlayGroup.innerHTML = '';
    this.facilitiesOverlayGroup.style.display = this.showFacilities ? '' : 'none';
    if (!Array.isArray(facilities)) return;

    const svgNS = 'http://www.w3.org/2000/svg';
    for (const fac of facilities) {
      if (fac.x_coord == null || fac.y_coord == null) continue;
      const keyId = fac.svg_element_id || `facility-id-${fac.id}`;

      const g = document.createElementNS(svgNS, 'g');
      g.setAttribute('transform', `translate(${fac.x_coord}, ${fac.y_coord})`);
      g.setAttribute('class', 'svg-facility-hitbox');
      g.setAttribute('data-room-id', keyId);
      g.setAttribute('data-facility-id', String(fac.id));
      g.setAttribute('tabindex', '0');
      g.setAttribute('role', 'button');
      g.setAttribute('aria-label', `${fac.facility_name} (${fac.category})`);

      const badgeCircle = document.createElementNS(svgNS, 'circle');
      badgeCircle.setAttribute('cx', '0');
      badgeCircle.setAttribute('cy', '0');
      badgeCircle.setAttribute('r', '11');
      badgeCircle.setAttribute('class', 'svg-facility-badge');
      g.appendChild(badgeCircle);

      let icon = 'ℹ️';
      const catLower = String(fac.category || '').toLowerCase();
      if (catLower.includes('restroom')) icon = '🚻';
      else if (catLower.includes('water')) icon = '💧';
      else if (catLower.includes('exit') || String(fac.facility_name || '').toLowerCase().includes('entr') || String(fac.facility_name || '').toLowerCase().includes('entry')) icon = '🚪';
      else if (catLower.includes('medical') || catLower.includes('first aid')) icon = '🩺';
      else if (catLower.includes('fire')) icon = '🧯';

      const txt = document.createElementNS(svgNS, 'text');
      txt.setAttribute('x', '0');
      txt.setAttribute('y', '4');
      txt.setAttribute('text-anchor', 'middle');
      txt.setAttribute('font-size', '11');
      txt.setAttribute('pointer-events', 'none');
      txt.textContent = icon;
      g.appendChild(txt);

      g.addEventListener('click', (e) => {
        if (this.hasMoved) return;
        e.stopPropagation();
        this.selectRoom(keyId);
      });

      g.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          this.selectRoom(keyId);
        }
      });

      g.addEventListener('mouseenter', () => {
        this._showTooltipForElement(g, keyId);
      });

      g.addEventListener('mouseleave', () => {
        this._hideTooltip();
      });

      this.facilitiesOverlayGroup.appendChild(g);
    }
  }

  selectRoom(svgElementId, triggerCallback = true) {
    this.clearSelection();

    if (!svgElementId || !this.transformGroup) return;

    const matching = this.transformGroup.querySelectorAll(
      `[id="${CSS.escape(svgElementId)}"], [data-room-id="${CSS.escape(svgElementId)}"]`
    );
    if (matching.length > 0) {
      matching.forEach(el => el.classList.add('svg-room--active'));
      this.selectedElementId = svgElementId;
    }

    const roomData = this.roomsBySvgId.get(svgElementId) || null;
    const facilityData = this.facilitiesBySvgId.get(svgElementId) || null;

    if (triggerCallback) {
      if (roomData && typeof this.options.onRoomSelect === 'function') {
        this.options.onRoomSelect(roomData);
      } else if (facilityData && typeof this.options.onFacilitySelect === 'function') {
        this.options.onFacilitySelect(facilityData);
      }

      this.container.dispatchEvent(new CustomEvent('map:select', {
        bubbles: true,
        detail: { id: svgElementId, room: roomData, facility: facilityData }
      }));
    }
  }

  clearSelection() {
    if (!this.transformGroup) return;
    this.transformGroup.querySelectorAll('.svg-room--active').forEach((el) => {
      el.classList.remove('svg-room--active');
    });
    this.selectedElementId = null;
  }

  _showTooltipForElement(el, id) {
    const room = this.roomsBySvgId.get(id);
    const facility = this.facilitiesBySvgId.get(id);

    if (room) {
      const restrictedBadge = room.is_restricted
        ? `<br><span class="badge badge--restricted" style="margin-top:4px;">🔒 Restricted Area — Public Transit Prohibited</span>`
        : '';
      this.tooltipEl.innerHTML = `
        <strong>${this._escapeHtml(room.room_number)}</strong> — ${this._escapeHtml(room.room_name)}
        ${room.department ? `<br><small class="text-muted">${this._escapeHtml(room.department)}</small>` : ''}
        ${room.category ? `<br><span class="badge badge--primary" style="margin-top:4px;">${this._escapeHtml(room.category)}</span>` : ''}
        ${restrictedBadge}
      `;
    } else if (facility) {
      this.tooltipEl.innerHTML = `
        <strong>${this._escapeHtml(facility.facility_name)}</strong>
        <br><span class="badge badge--primary">${this._escapeHtml(facility.category)}</span>
      `;
    } else {
      this.tooltipEl.innerHTML = `<strong>${this._escapeHtml(id)}</strong>`;
    }

    this.tooltipEl.style.display = 'block';
  }

  _updateTooltipPosition(e) {
    if (!this.tooltipEl || this.tooltipEl.style.display === 'none') return;
    const rect = this.container.getBoundingClientRect();
    const x = e.clientX - rect.left;
    const y = e.clientY - rect.top;
    this.tooltipEl.style.left = `${x}px`;
    this.tooltipEl.style.top = `${y}px`;
  }

  _hideTooltip() {
    if (this.tooltipEl) {
      this.tooltipEl.style.display = 'none';
    }
  }

  _showLoadingState() {
    this.container.innerHTML = `
      <div class="loading-state">
        <span class="spinner spinner--lg" aria-hidden="true"></span>
        <p class="text-muted">Loading floor blueprint…</p>
      </div>
    `;
    this.container.appendChild(this.tooltipEl);
    if (this.zoomHintEl) this.container.appendChild(this.zoomHintEl);
  }

  renderEmptyState(htmlMessage) {
    this.container.innerHTML = `
      <div class="map-empty-state text-center" style="
        height: 100%;
        min-height: 420px;
        display: flex;
        flex-direction: column;
        align-items: center;
        justify-content: center;
        padding: var(--space-8, 32px);
        background: var(--clr-surface-alt, #1A1724);
      ">
        <div style="font-size: 3rem; margin-bottom: var(--space-4, 16px);" aria-hidden="true">📐</div>
        <h3 style="font-size: var(--text-lg, 1.125rem); color: var(--clr-text, #F3F0F8); margin-bottom: var(--space-2, 8px);">
          Interactive Map Ready
        </h3>
        <p style="max-width: 44ch; font-size: var(--text-sm, 0.875rem); color: var(--clr-text-muted, #A6A0B5); line-height: 1.6;">
          ${htmlMessage}
        </p>
      </div>
    `;
    this.container.appendChild(this.tooltipEl);
    if (this.zoomHintEl) this.container.appendChild(this.zoomHintEl);
    this.svgElement = null;
    this.transformGroup = null;
    this.originalLayer = null;
  }

  /**
   * Zoom In by zoomStep around viewport center.
   */
  zoomIn() {
    const rect = this.container.getBoundingClientRect();
    const outerPt = this._outerSvgCoordsFromClient(rect.left + rect.width / 2, rect.top + rect.height / 2);
    this.isUserZoomed = true;
    this._zoomAtOuterPoint(this.options.zoomStep, outerPt.x, outerPt.y);
  }

  /**
   * Zoom Out by zoomStep around viewport center.
   */
  zoomOut() {
    const rect = this.container.getBoundingClientRect();
    const outerPt = this._outerSvgCoordsFromClient(rect.left + rect.width / 2, rect.top + rect.height / 2);
    this.isUserZoomed = true;
    this._zoomAtOuterPoint(1 / this.options.zoomStep, outerPt.x, outerPt.y);
  }

  /**
   * Reset Zoom / Fit to Screen.
   */
  resetView() {
    this.fitToScreen();
  }

  _escapeHtml(str) {
    if (!str) return '';
    return String(str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }
}

window.CampusMapViewer = CampusMapViewer;
