// The desktop lane grid: one column per lane that holds rows, but never a
// column narrower than --board-lane-min (board.css), so a laptop wraps lanes
// instead of cutting every row. On the phone the lanes stack and the CSS reads
// none of what is set here.

// The pane carries the drawn column count as --board-lanes, so the project
// filter above stays exactly one lane wide.
export function sizeLaneGrid(grid) {
  const lanes = Array.from(grid.children).filter(function (el) {
    return !el.classList.contains('is-empty');
  });
  const style = getComputedStyle(grid);
  const min = parseFloat(style.getPropertyValue('--board-lane-min'));
  const gap = parseFloat(style.columnGap);
  const width = grid.clientWidth;
  // A hidden grid has no width to fit: its next render or resize sizes it.
  const fit = min && width ? Math.floor((width + gap) / (min + gap)) : lanes.length;
  const columns = Math.max(1, Math.min(lanes.length, fit));
  grid.parentElement.style.setProperty('--board-lanes', String(columns));

  // The Backlog is far the longest lane: when lanes wrap it keeps the first
  // column to itself, so none lands under it.
  const wraps = columns > 1 && lanes.length > columns && lanes[0].dataset.col === 'backlog';
  grid.classList.toggle('is-wrapped', wraps);
  if (wraps) {
    const rows = Math.ceil((lanes.length - 1) / (columns - 1));
    grid.style.setProperty('--board-wrap-fixed-rows', String(rows - 1));
  }
}

// Re-fit on a window or layout resize. The toolbar is watched, not the grid:
// it has the grid's width, and no column count changes its height, so sizing
// from its callback cannot feed back into the observer.
export function watchLaneGrid(grid) {
  if (typeof ResizeObserver !== 'function') return;
  const toolbar = grid.parentElement.querySelector('.board-toolbar');
  new ResizeObserver(function () { sizeLaneGrid(grid); }).observe(toolbar);
}
