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

  const wraps = columns > 1 && lanes.length > columns;
  grid.classList.toggle('is-wrapped', wraps);
  if (wraps) packLanes(grid, lanes, columns, gap);
  else unpackLanes(grid);
}

function unpackLanes(grid) {
  grid.style.gridTemplateRows = '';
  Array.from(grid.children).forEach(function (el) {
    el.style.gridColumn = '';
    el.style.gridRow = '';
  });
}

// Wrapped lanes: a plain grid row is as tall as its tallest lane, which would
// leave a wider gap under every shorter one. So each lane starts one gap under
// the lane above it in its own column, and the row tracks are cut at those
// edges. The empty strips follow the lowest column.
function packLanes(grid, lanes, columns, gap) {
  // The Backlog is far the longest lane: it keeps the first column to itself,
  // so none lands under it.
  const solo = lanes[0].dataset.col === 'backlog' ? 1 : 0;
  function columnOf(i) { return i < solo ? 0 : solo + ((i - solo) % (columns - solo)); }
  // Columns first, so each height is read at its final width. Nothing else is
  // cleared on the way: a page that shortened mid-fit would jump its scroll.
  Array.from(grid.children).forEach(function (el) {
    const i = lanes.indexOf(el);
    el.style.gridColumn = i < 0 ? '' : String(columnOf(i) + 1);
  });

  const ends = new Array(columns).fill(0);
  const placed = [];
  function place(el, top) {
    const bottom = top + el.getBoundingClientRect().height + gap;
    placed.push({ el: el, top: top, bottom: bottom });
    return bottom;
  }
  lanes.forEach(function (lane, i) {
    ends[columnOf(i)] = place(lane, ends[columnOf(i)]);
  });
  let end = Math.max.apply(null, ends);
  Array.from(grid.children).forEach(function (el) {
    if (el.classList.contains('is-empty')) end = place(el, end);
  });

  const edges = Array.from(new Set(placed.flatMap(function (p) { return [p.top, p.bottom]; })))
    .sort(function (a, b) { return a - b; });
  grid.style.gridTemplateRows = edges.slice(1)
    .map(function (edge, i) { return (edge - edges[i]) + 'px'; }).join(' ');
  placed.forEach(function (p) {
    p.el.style.gridRow = (edges.indexOf(p.top) + 1) + ' / ' + (edges.indexOf(p.bottom) + 1);
  });
}

// Re-fit on a window or layout resize, and when a lane changes height (a fold,
// a drawer, a card that arrives after the render). The toolbar stands for the
// grid's width. Neither it nor a lane changes size by being placed, so sizing
// from the callback cannot feed back into the observer.
export function watchLaneGrid(grid) {
  if (typeof ResizeObserver !== 'function') return;
  const observer = new ResizeObserver(function () { sizeLaneGrid(grid); });
  observer.observe(grid.parentElement.querySelector('.board-toolbar'));
  Array.from(grid.children).forEach(function (el) { observer.observe(el); });
}
