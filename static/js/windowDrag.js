import { clearRightDock, makeEdgeDockController } from './modalSnap.js';
import { clearPreview, previewZoneAt, snapModalToZone, unsnap } from './tileManager.js';
import { clamp, makeWindowResizable } from './windowResize.js';
import { controls, trackPointer } from './windowPointer.js';

export function makeWindowDraggable(modal, options) {
  const { content, header, fsClass } = options;
  if (!content || !header || header.classList.contains('window-grab')) return;
  header.classList.add('window-grab');
  const docked = () => modal.matches('.modal-left-docked, .modal-right-docked');
  const fullscreen = () => fsClass && modal.classList.contains(fsClass);
  const skip = options.skipSelector ? controls + ', ' + options.skipSelector : controls;
  const right = options.enableDock !== false && makeEdgeDockController(modal, 'right');
  const left = right && options.enableLeftDock !== false && makeEdgeDockController(modal, 'left');
  const tile = header.matches('.modal-header') && modal.matches('.modal, .research-overlay');

  if (options.enableResize !== false) {
    makeWindowResizable(content, {
      minWidth: options.minWidth, minHeight: options.minHeight,
      isLocked: () => fullscreen() || docked() || !!content.dataset._tileZone,
      storageKey: options.resizeStorageKey || ((modal.id || content.id) && 'winsize-' + (modal.id || content.id)),
    });
  }

  header.addEventListener('pointerdown', e => {
    if (e.target.closest(skip)) return;
    const initial = content.getBoundingClientRect();
    const fraction = (e.clientX - initial.left) / initial.width;
    const offsetY = e.clientY - initial.top;
    let rect, zone, x, y;

    function move(cx, cy) {
      if (!rect) {
        modal.classList.add('modal-dragging');
        content.style.animation = 'none';
        if (docked()) clearRightDock(modal);
        if (content.dataset._tileZone) unsnap(content);
        if (fullscreen()) options.onExitFullscreen?.(cx, cy);
        rect = content.getBoundingClientRect();
        Object.assign(content.style, {
          position: 'fixed', margin: '0', right: 'auto', bottom: 'auto',
          left: '0px', top: '0px', width: 'min(' + rect.width + 'px, 100vw)', transform: 'none',
        });
      }
      x = clamp(cx - fraction * rect.width, 0, window.innerWidth - rect.width);
      y = clamp(cy - offsetY, 0, window.innerHeight - rect.height);
      zone = tile && previewZoneAt(cx, cy, modal, !!right);
      if (zone) {
        if (right) right.release();
        if (left) left.release();
      } else {
        if (right) right.onMove(cx);
        if (left) left.onMove(cx);
      }
      content.style.transform = 'translate3d(' + x + 'px,' + y + 'px,0)';
    }

    trackPointer(e, e.target, move, commit => {
      if (!rect) return;
      Object.assign(content.style, { left: x + 'px', top: y + 'px', transform: 'none' });
      const dock = [right, left].find(side => side && side.hovering());
      clearPreview();
      if (right) right.release();
      if (left) left.release();
      modal.classList.remove('modal-dragging');
      if (!commit) return;
      if (zone) snapModalToZone(modal, zone);
      else if (dock) dock.commit();
      else options.onDragEnd?.({ rect: content.getBoundingClientRect() });
    });
  });
}
