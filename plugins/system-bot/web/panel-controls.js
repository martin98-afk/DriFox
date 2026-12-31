// PI Bot 0.3.110 renderer, Apache-2.0. DriFox split-pane adaptation. See NOTICE.txt.
// 控件和媒体共用同一组图标、头像、附件预览及动效缓存。
const DriBotControls = (() => {
  // upstream/icons-static.mjs
  var icons = { "PlusIcon": { "tag": "svg", "props": { "width": 18, "height": 18, "viewBox": "0 0 20 20", "aria-hidden": true }, "children": [{ "tag": "path", "props": { "d": "M10 3.5v13M3.5 10h13", "stroke": "currentColor", "strokeWidth": 1.6, "strokeLinecap": "round" }, "children": [] }] }, "SearchIcon": { "tag": "svg", "props": { "width": 16, "height": 16, "viewBox": "0 0 20 20", "aria-hidden": true }, "children": [{ "tag": "circle", "props": { "cx": 8.5, "cy": 8.5, "r": 5.5, "stroke": "currentColor", "strokeWidth": 1.6, "fill": "none" }, "children": [] }, { "tag": "path", "props": { "d": "M13 13l4 4", "stroke": "currentColor", "strokeWidth": 1.6, "strokeLinecap": "round" }, "children": [] }] }, "PeopleIcon": { "tag": "svg", "props": { "width": 14, "height": 14, "viewBox": "0 0 20 20", "fill": "none", "stroke": "currentColor", "strokeWidth": 1.5, "strokeLinecap": "round", "aria-hidden": true }, "children": [{ "tag": "circle", "props": { "cx": 7.5, "cy": 7, "r": 3 }, "children": [] }, { "tag": "path", "props": { "d": "M2 16.5c.6-2.8 2.8-4.5 5.5-4.5s4.9 1.7 5.5 4.5" }, "children": [] }, { "tag": "path", "props": { "d": "M13 4.3a3 3 0 0 1 0 5.4M15 12.4c1.6.6 2.6 2 3 4.1" }, "children": [] }] }, "ArrowUpIcon": { "tag": "svg", "props": { "width": 16, "height": 16, "viewBox": "0 0 20 20", "aria-hidden": true }, "children": [{ "tag": "path", "props": { "d": "M10 16V4M5 9l5-5 5 5", "stroke": "currentColor", "strokeWidth": 1.8, "fill": "none", "strokeLinecap": "round", "strokeLinejoin": "round" }, "children": [] }] }, "CloseIcon": { "tag": "svg", "props": { "width": 16, "height": 16, "viewBox": "0 0 20 20", "aria-hidden": true }, "children": [{ "tag": "path", "props": { "d": "M5 5l10 10M15 5L5 15", "stroke": "currentColor", "strokeWidth": 1.6, "strokeLinecap": "round" }, "children": [] }] }, "SwitchIcon": { "tag": "svg", "props": { "width": 15, "height": 15, "viewBox": "0 0 20 20", "fill": "none", "stroke": "currentColor", "strokeWidth": 1.5, "strokeLinecap": "round", "strokeLinejoin": "round", "aria-hidden": true }, "children": [[{ "tag": "path", "props": { "key": 0, "d": "M4 7h9.5M10.5 3.5L14 7l-3.5 3.5" }, "children": [] }, { "tag": "path", "props": { "key": 1, "d": "M16 13H6.5M9.5 9.5L6 13l3.5 3.5" }, "children": [] }]] }, "MemoryIcon": { "tag": "svg", "props": { "width": 15, "height": 15, "viewBox": "0 0 20 20", "fill": "none", "stroke": "currentColor", "strokeWidth": 1.5, "strokeLinecap": "round", "strokeLinejoin": "round", "aria-hidden": true }, "children": [[{ "tag": "path", "props": { "key": 0, "d": "M5.5 3.5h8A1.5 1.5 0 0 1 15 5v10a1.5 1.5 0 0 1-1.5 1.5h-8z" }, "children": [] }, { "tag": "path", "props": { "key": 1, "d": "M5.5 3.5v13" }, "children": [] }, { "tag": "path", "props": { "key": 2, "d": "M8.5 7.5h3.5M8.5 10.5h2.5" }, "children": [] }, { "tag": "path", "props": { "key": 3, "d": "M12 3.5v4l1-.8 1 .8" }, "children": [] }]] }, "GearIcon": { "tag": "svg", "props": { "width": 15, "height": 15, "viewBox": "0 0 20 20", "fill": "none", "stroke": "currentColor", "strokeWidth": 1.5, "strokeLinecap": "round", "strokeLinejoin": "round", "aria-hidden": true }, "children": [[{ "tag": "path", "props": { "key": 0, "d": "M10 7.4a2.6 2.6 0 1 1 0 5.2 2.6 2.6 0 0 1 0-5.2z" }, "children": [] }, { "tag": "path", "props": { "key": 1, "d": "M7.85 4.4l.29-1.87a7.7 7.7 0 0 1 3.72 0l.29 1.87a6 6 0 0 1 1.63.94l1.76-.69a7.7 7.7 0 0 1 1.86 3.23l-1.47 1.18a6 6 0 0 1 0 1.88l1.47 1.18a7.7 7.7 0 0 1-1.86 3.23l-1.76-.69a6 6 0 0 1-1.63.94l-.29 1.87a7.7 7.7 0 0 1-3.72 0l-.29-1.87a6 6 0 0 1-1.63-.94l-1.76.69a7.7 7.7 0 0 1-1.86-3.23l1.47-1.18a6 6 0 0 1 0-1.88L2.6 7.88a7.7 7.7 0 0 1 1.86-3.23l1.76.69a6 6 0 0 1 1.63-.94z" }, "children": [] }]] }, "DotsIcon": { "tag": "svg", "props": { "width": 15, "height": 15, "viewBox": "0 0 20 20", "fill": "none", "stroke": "currentColor", "strokeWidth": 1.5, "strokeLinecap": "round", "strokeLinejoin": "round", "aria-hidden": true }, "children": [[{ "tag": "path", "props": { "key": 0, "d": "M5 10h.01M10 10h.01M15 10h.01" }, "children": [] }]] }, "ChatsIcon": { "tag": "svg", "props": { "width": 15, "height": 15, "viewBox": "0 0 20 20", "fill": "none", "stroke": "currentColor", "strokeWidth": 1.5, "strokeLinecap": "round", "strokeLinejoin": "round", "aria-hidden": true }, "children": [[{ "tag": "path", "props": { "key": 0, "d": "M3.5 5.5A1.5 1.5 0 0 1 5 4h7a1.5 1.5 0 0 1 1.5 1.5V10A1.5 1.5 0 0 1 12 11.5H8L5 14v-2.5A1.5 1.5 0 0 1 3.5 10z" }, "children": [] }, { "tag": "path", "props": { "key": 1, "d": "M13.5 7.5H15A1.5 1.5 0 0 1 16.5 9v4.5A1.5 1.5 0 0 1 15 15v2l-2.5-2h-3A1.5 1.5 0 0 1 8 13.5V13" }, "children": [] }]] }, "ClockIcon": { "tag": "svg", "props": { "width": 15, "height": 15, "viewBox": "0 0 20 20", "fill": "none", "stroke": "currentColor", "strokeWidth": 1.5, "strokeLinecap": "round", "strokeLinejoin": "round", "aria-hidden": true }, "children": [[{ "tag": "path", "props": { "key": 0, "d": "M10 3.5a6.5 6.5 0 1 1 0 13 6.5 6.5 0 0 1 0-13z" }, "children": [] }, { "tag": "path", "props": { "key": 1, "d": "M10 6.5V10l2.5 1.5" }, "children": [] }]] }, "PaperclipIcon": { "tag": "svg", "props": { "width": 15, "height": 15, "viewBox": "0 0 20 20", "fill": "none", "stroke": "currentColor", "strokeWidth": 1.5, "strokeLinecap": "round", "strokeLinejoin": "round", "aria-hidden": true }, "children": [[{ "tag": "path", "props": { "key": 0, "d": "M15.5 9.5l-5.6 5.6a3.4 3.4 0 0 1-4.8-4.8l6.1-6.1a2.25 2.25 0 0 1 3.2 3.2l-6 6a1.1 1.1 0 0 1-1.6-1.6l5.5-5.5" }, "children": [] }]] }, "ChevronLeftIcon": { "tag": "svg", "props": { "width": 16, "height": 16, "viewBox": "0 0 20 20", "fill": "none", "stroke": "currentColor", "strokeWidth": 1.6, "strokeLinecap": "round", "strokeLinejoin": "round", "aria-hidden": true }, "children": [{ "tag": "path", "props": { "d": "M12.5 4.5L7 10l5.5 5.5" }, "children": [] }] }, "ShareIcon": { "tag": "svg", "props": { "width": 16, "height": 16, "viewBox": "0 0 20 20", "fill": "none", "stroke": "currentColor", "strokeWidth": 1.6, "strokeLinecap": "round", "strokeLinejoin": "round", "aria-hidden": true }, "children": [{ "tag": "path", "props": { "d": "M10 12.5V3M6.5 6.5L10 3l3.5 3.5M4 11v4.5A1.5 1.5 0 0 0 5.5 17h9a1.5 1.5 0 0 0 1.5-1.5V11" }, "children": [] }] }, "PencilIcon": { "tag": "svg", "props": { "width": 15, "height": 15, "viewBox": "0 0 20 20", "fill": "none", "stroke": "currentColor", "strokeWidth": 1.5, "strokeLinecap": "round", "strokeLinejoin": "round", "aria-hidden": true }, "children": [[{ "tag": "path", "props": { "key": 0, "d": "M9 4H6a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h8a2 2 0 0 0 2-2v-3" }, "children": [] }, { "tag": "path", "props": { "key": 1, "d": "M14.3 3.7a1.6 1.6 0 0 1 2.3 2.3L10.5 12l-3 .8.8-3z" }, "children": [] }]] }, "TrashIcon": { "tag": "svg", "props": { "width": 15, "height": 15, "viewBox": "0 0 20 20", "fill": "none", "stroke": "currentColor", "strokeWidth": 1.5, "strokeLinecap": "round", "strokeLinejoin": "round", "aria-hidden": true }, "children": [[{ "tag": "path", "props": { "key": 0, "d": "M3.5 5.5h13" }, "children": [] }, { "tag": "path", "props": { "key": 1, "d": "M8 5.5V4a1 1 0 0 1 1-1h2a1 1 0 0 1 1 1v1.5" }, "children": [] }, { "tag": "path", "props": { "key": 2, "d": "M5 5.5l.7 10A1.5 1.5 0 0 0 7.2 17h5.6a1.5 1.5 0 0 0 1.5-1.5l.7-10" }, "children": [] }, { "tag": "path", "props": { "key": 3, "d": "M8.5 9v4.5M11.5 9v4.5" }, "children": [] }]] }, "DuplicateIcon": { "tag": "svg", "props": { "width": 15, "height": 15, "viewBox": "0 0 20 20", "fill": "none", "stroke": "currentColor", "strokeWidth": 1.5, "strokeLinecap": "round", "strokeLinejoin": "round", "aria-hidden": true }, "children": [[{ "tag": "path", "props": { "key": 0, "d": "M7 7h8.5v9.5H7z" }, "children": [] }, { "tag": "path", "props": { "key": 1, "d": "M4.5 13V3.5H13" }, "children": [] }, { "tag": "path", "props": { "key": 2, "d": "M11.25 9.5v4.5M9 11.75h4.5" }, "children": [] }]] }, "CopyIcon": { "tag": "svg", "props": { "width": 15, "height": 15, "viewBox": "0 0 20 20", "fill": "none", "stroke": "currentColor", "strokeWidth": 1.5, "strokeLinecap": "round", "strokeLinejoin": "round", "aria-hidden": true }, "children": [[{ "tag": "path", "props": { "key": 0, "d": "M8.5 7h6A1.5 1.5 0 0 1 16 8.5v6a1.5 1.5 0 0 1-1.5 1.5h-6A1.5 1.5 0 0 1 7 14.5v-6A1.5 1.5 0 0 1 8.5 7z" }, "children": [] }, { "tag": "path", "props": { "key": 1, "d": "M4 12.5V5.5A1.5 1.5 0 0 1 5.5 4H13" }, "children": [] }]] }, "CheckIcon": { "tag": "svg", "props": { "width": 15, "height": 15, "viewBox": "0 0 20 20", "fill": "none", "stroke": "currentColor", "strokeWidth": 1.5, "strokeLinecap": "round", "strokeLinejoin": "round", "aria-hidden": true }, "children": [[{ "tag": "path", "props": { "key": 0, "d": "M4.5 10.5l3.5 3.5 7.5-8" }, "children": [] }]] }, "DownloadIcon": { "tag": "svg", "props": { "width": 15, "height": 15, "viewBox": "0 0 20 20", "fill": "none", "stroke": "currentColor", "strokeWidth": 1.5, "strokeLinecap": "round", "strokeLinejoin": "round", "aria-hidden": true }, "children": [[{ "tag": "path", "props": { "key": 0, "d": "M10 3.5v9" }, "children": [] }, { "tag": "path", "props": { "key": 1, "d": "M6.5 9.5L10 13l3.5-3.5" }, "children": [] }, { "tag": "path", "props": { "key": 2, "d": "M4 16h12" }, "children": [] }]] }, "ReplyIcon": { "tag": "svg", "props": { "width": 15, "height": 15, "viewBox": "0 0 20 20", "fill": "none", "stroke": "currentColor", "strokeWidth": 1.5, "strokeLinecap": "round", "strokeLinejoin": "round", "aria-hidden": true }, "children": [[{ "tag": "path", "props": { "key": 0, "d": "M8 5L4 9l4 4" }, "children": [] }, { "tag": "path", "props": { "key": 1, "d": "M4 9h7.5a4.5 4.5 0 0 1 4.5 4.5V15" }, "children": [] }]] }, "MicIcon": { "tag": "svg", "props": { "width": 16, "height": 16, "viewBox": "0 0 20 20", "fill": "none", "stroke": "currentColor", "strokeWidth": 1.6, "strokeLinecap": "round", "aria-hidden": true }, "children": [{ "tag": "rect", "props": { "x": 7, "y": 2.5, "width": 6, "height": 10, "rx": 3, "fill": "currentColor", "stroke": "none" }, "children": [] }, { "tag": "path", "props": { "d": "M4.5 9.5a5.5 5.5 0 0 0 11 0M10 15v2.5" }, "children": [] }] }, "WaveIcon": { "tag": "svg", "props": { "width": 16, "height": 16, "viewBox": "0 0 20 20", "fill": "currentColor", "aria-hidden": true }, "children": [[{ "tag": "rect", "props": { "key": 3, "x": 2, "y": 7.5, "width": 2, "height": 5, "rx": 1 }, "children": [] }, { "tag": "rect", "props": { "key": 6.5, "x": 5.5, "y": 4.5, "width": 2, "height": 11, "rx": 1 }, "children": [] }, { "tag": "rect", "props": { "key": 10, "x": 9, "y": 2.5, "width": 2, "height": 15, "rx": 1 }, "children": [] }, { "tag": "rect", "props": { "key": 13.5, "x": 12.5, "y": 5.5, "width": 2, "height": 9, "rx": 1 }, "children": [] }, { "tag": "rect", "props": { "key": 17, "x": 16, "y": 8, "width": 2, "height": 4, "rx": 1 }, "children": [] }]] }, "SmileIcon": { "tag": "svg", "props": { "width": 15, "height": 15, "viewBox": "0 0 20 20", "fill": "none", "stroke": "currentColor", "strokeWidth": 1.5, "strokeLinecap": "round", "strokeLinejoin": "round", "aria-hidden": true }, "children": [[{ "tag": "path", "props": { "key": 0, "d": "M10 3.5a6.5 6.5 0 1 1 0 13 6.5 6.5 0 0 1 0-13z" }, "children": [] }, { "tag": "path", "props": { "key": 1, "d": "M7.3 11.6a3.4 3.4 0 0 0 5.4 0" }, "children": [] }, { "tag": "path", "props": { "key": 2, "d": "M7.75 8.25h.01M12.25 8.25h.01" }, "children": [] }]] }, "GaugeIcon": { "tag": "svg", "props": { "width": 15, "height": 15, "viewBox": "0 0 20 20", "fill": "none", "stroke": "currentColor", "strokeWidth": 1.5, "strokeLinecap": "round", "strokeLinejoin": "round", "aria-hidden": true }, "children": [[{ "tag": "path", "props": { "key": 0, "d": "M3.5 13.5a6.5 6.5 0 1 1 13 0" }, "children": [] }, { "tag": "path", "props": { "key": 1, "d": "M10 13.5l3-4" }, "children": [] }, { "tag": "path", "props": { "key": 2, "d": "M10 13.5h.01" }, "children": [] }]] }, "ConnectorIcon": { "tag": "svg", "props": { "width": 15, "height": 15, "viewBox": "0 0 20 20", "fill": "none", "stroke": "currentColor", "strokeWidth": 1.5, "strokeLinecap": "round", "strokeLinejoin": "round", "aria-hidden": true }, "children": [[{ "tag": "path", "props": { "key": 0, "d": "M7 10a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0z" }, "children": [] }, { "tag": "path", "props": { "key": 1, "d": "M18 10a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0z" }, "children": [] }, { "tag": "path", "props": { "key": 2, "d": "M7 10h6" }, "children": [] }]] }, "ChevronRightIcon": { "tag": "svg", "props": { "width": 14, "height": 14, "viewBox": "0 0 20 20", "fill": "none", "stroke": "currentColor", "strokeWidth": 1.6, "strokeLinecap": "round", "strokeLinejoin": "round", "aria-hidden": true }, "children": [{ "tag": "path", "props": { "d": "M7.5 4.5L13 10l-5.5 5.5" }, "children": [] }] }, "PinMarkIcon": { "tag": "svg", "props": { "width": 12, "height": 12, "viewBox": "0 0 20 20", "fill": "currentColor", "aria-hidden": true }, "children": [{ "tag": "g", "props": { "transform": "rotate(45 10 10)" }, "children": [{ "tag": "path", "props": { "d": "M8 2.5h4a.9.9 0 0 1 0 1.8h-.4v4.1c0 1.4 1.1 2.6 2.6 3.1l.7.3v1.5H5.1v-1.5l.7-.3c1.5-.5 2.6-1.7 2.6-3.1V4.3H8a.9.9 0 0 1 0-1.8z" }, "children": [] }, { "tag": "path", "props": { "d": "M9.35 13.3h1.3v3.6L10 18l-.65-1.1z" }, "children": [] }] }] }, "GoArrow": { "tag": "svg", "props": { "width": 14, "height": 14, "viewBox": "-12 -12 24 24", "fill": "none", "stroke": "currentColor", "strokeWidth": 2.2, "strokeLinecap": "round", "strokeLinejoin": "round", "aria-hidden": true }, "children": [{ "tag": "path", "props": { "d": "M-7 0H7M2 -5L7 0L2 5" }, "children": [] }] } };

  // dom.mjs
  var lineIcon = (paths) => ({ tag: "svg", props: { width: 20, height: 20, viewBox: "0 0 20 20", fill: "none", stroke: "currentColor", strokeWidth: 1.5, strokeLinecap: "round", strokeLinejoin: "round", "aria-hidden": true }, children: paths.map((d) => ({ tag: "path", props: { d } })) });
  var menuIcons = {
    QuoteIcon: lineIcon(["M4 10h4v6H2v-5c0-4 2-6 6-7v3c-2 .5-3.3 1.5-4 3Z", "M14 10h4v6h-6v-5c0-4 2-6 6-7v3c-2 .5-3.3 1.5-4 3Z"]),
    SkillIcon: lineIcon(["M11.5 2 4 11h5l-.5 7L16 9h-5z"]),
    TranscriptIcon: lineIcon(["M4 3h12v14H4Z", "M7 7h6M7 10h6M7 13h4"]),
    CallEndIcon: lineIcon(["M3 12a10 10 0 0 1 14 0l-2.3 3-3-1v-2a8 8 0 0 0-3.4 0v2l-3 1Z"]),
    MicOffIcon: lineIcon(["M3 3l14 14", "M7 7V5a3 3 0 0 1 6 0v5", "M4 9v1a6 6 0 0 0 10.4 4.1M16 9v1", "M10 16v3M7 19h6"]),
    ExpandIcon: lineIcon(["M3 8V3h5M12 3h5v5M17 12v5h-5M8 17H3v-5"]),
    FileIcon: lineIcon(["M5 2.5h6l4 4v11H5Z", "M11 2.5v4h4", "M7.5 10h5M7.5 13h5"]),
    ImageIcon: lineIcon(["M3 3h14v14H3Z", "M3 14l4.5-5 3 3 2-2L17 15", "M12.5 6h.01"]),
    ModelIcon: lineIcon(["M11.5 2.5 13 7l4.5 1.5L13 10l-1.5 4.5L10 10 5.5 8.5 10 7Z", "M4 12l.9 2.6L7.5 15.5l-2.6.9L4 19l-.9-2.6L.5 15.5l2.6-.9Z"]),
    FolderIcon: lineIcon(["M2.5 5.5A1.5 1.5 0 0 1 4 4h4l2 2h6A1.5 1.5 0 0 1 17.5 7.5v7A1.5 1.5 0 0 1 16 16H4a1.5 1.5 0 0 1-1.5-1.5Z"]),
    // Same cloud and arrow geometry as the pinned upstream CloudDownloadIcon.
    ServerIcon: lineIcon(["M4 3.5h12v5H4z", "M4 11.5h12v5H4z", "M6.5 6h.1M6.5 14h.1"]),
    ChevronDownIcon: lineIcon(["m5 7.5 5 5 5-5"]),
    RefreshIcon: lineIcon(["M16.5 8a6.5 6.5 0 0 0-11-3L3 7.5", "M3 3v4.5h4.5", "M3.5 12a6.5 6.5 0 0 0 11 3l2.5-2.5", "M17 17v-4.5h-4.5"]),
    CloudDownloadIcon: lineIcon(["M6.5 15.25H5.75a3.25 3.25 0 0 1-.55-6.45 4.75 4.75 0 0 1 9.2-1.1 3.75 3.75 0 0 1 .1 7.55H13.5", "M10 9.75v7", "M7.75 14.5L10 16.75l2.25-2.25"]),
    SidebarIcon: lineIcon(["M5.5 4h9A2.5 2.5 0 0 1 17 6.5v7a2.5 2.5 0 0 1-2.5 2.5h-9A2.5 2.5 0 0 1 3 13.5v-7A2.5 2.5 0 0 1 5.5 4Z", "M8 4v12"]),
    SidePanelIcon: lineIcon(["M5 3.75h10A1.25 1.25 0 0 1 16.25 5v10A1.25 1.25 0 0 1 15 16.25H5A1.25 1.25 0 0 1 3.75 15V5A1.25 1.25 0 0 1 5 3.75Z", "M12.25 3.75v12.5"]),
    EyeIcon: lineIcon(["M2.5 10s2.8-5 7.5-5 7.5 5 7.5 5-2.8 5-7.5 5-7.5-5-7.5-5Z", "M10 7.2a2.8 2.8 0 1 0 0 5.6 2.8 2.8 0 0 0 0-5.6Z"]),
    EyeOffIcon: lineIcon(["M3 3l14 14", "M8.6 5.2A8.2 8.2 0 0 1 10 5c4.7 0 7.5 5 7.5 5a12 12 0 0 1-2 2.6", "M12.2 14.5A7.1 7.1 0 0 1 10 15c-4.7 0-7.5-5-7.5-5a12 12 0 0 1 3-3.4"]),
    QwenIcon: { tag: "svg", props: { width: 20, height: 20, viewBox: "0 0 20 20", "aria-hidden": true }, children: [{ tag: "circle", props: { cx: 9, cy: 9, r: 5.5, fill: "none", stroke: "currentColor", "stroke-width": 2 } }, { tag: "path", props: { d: "M12.7 12.7 17 17", fill: "none", stroke: "currentColor", "stroke-width": 2, "stroke-linecap": "round" } }, { tag: "circle", props: { cx: 9, cy: 9, r: 1.5, fill: "currentColor" } }] },
    VolcengineIcon: { tag: "svg", props: { width: 20, height: 20, viewBox: "0 0 20 20", "aria-hidden": true }, children: [{ tag: "path", props: { d: "M10 2c1.3 3.1 4.6 4.2 4.6 7.8A4.6 4.6 0 1 1 6 6.5c.8 1.2 1.8 1.7 2.7 2.1C8.5 6.1 9.4 4.3 10 2Z", fill: "currentColor" } }, { tag: "path", props: { d: "M10 8.2c.8 1.1 2.1 1.8 2.1 3.4a2.1 2.1 0 1 1-4.2 0c0-.9.8-1.8 2.1-3.4Z", fill: "var(--bt-card)" } }] },
    OpenAIIcon: { tag: "svg", props: { width: 20, height: 20, viewBox: "0 0 20 20", "aria-hidden": true }, children: [{ tag: "path", props: { d: "M10 3.1a3.1 3.1 0 0 1 5.4 2.1 3.1 3.1 0 0 1 1.2 5.9 3.1 3.1 0 0 1-3.2 4.9 3.1 3.1 0 0 1-5.4-2.1 3.1 3.1 0 0 1-1.2-5.9A3.1 3.1 0 0 1 10 3.1Z", fill: "none", stroke: "currentColor", "stroke-width": 1.6 } }, { tag: "path", props: { d: "m7.7 8.2 4.6 2.6m-4.6 1 4.6-2.6m-2.3-4.1v5.3m2.3 4.1V9.2", fill: "none", stroke: "currentColor", "stroke-width": 1.3, "stroke-linecap": "round" } }] },
    WhisperIcon: { tag: "svg", props: { width: 20, height: 20, viewBox: "0 0 20 20", "aria-hidden": true }, children: [{ tag: "path", props: { d: "M3 10h1.5m2-3v6m2-8v10m2-7v4m2-6v8m2-5v2m2-1h1.5", fill: "none", stroke: "currentColor", "stroke-width": 1.8, "stroke-linecap": "round" } }] },
    CustomApiIcon: { tag: "svg", props: { width: 20, height: 20, viewBox: "0 0 20 20", "aria-hidden": true }, children: [{ tag: "path", props: { d: "M4 5h12M4 10h12M4 15h12", fill: "none", stroke: "currentColor", "stroke-width": 1.6, "stroke-linecap": "round" } }, { tag: "circle", props: { cx: 8, cy: 5, r: 1.8, fill: "currentColor" } }, { tag: "circle", props: { cx: 13, cy: 10, r: 1.8, fill: "currentColor" } }, { tag: "circle", props: { cx: 7, cy: 15, r: 1.8, fill: "currentColor" } }] },
    GithubIcon: { tag: "svg", props: { width: 20, height: 20, viewBox: "0 0 16 16", fill: "currentColor", "aria-hidden": true }, children: [{ tag: "path", props: { d: "M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z" } }] },
    VoiceIcon: lineIcon(["M3 8v4M5.8 5.5v9M8.6 3v14M11.4 6v8M14.2 4.5v11M17 8v4"]),
    InfoIcon: lineIcon(["M10 2a8 8 0 1 0 0 16 8 8 0 0 0 0-16Z", "M10 9v5M10 6h.01"]),
    KeyIcon: lineIcon(["M8.5 11.5a4 4 0 1 1 0-5.7 4 4 0 0 1 0 5.7Z", "M8.5 11.5L15 18l2-2-2-2 1.5-1.5-2-2-1.5 1.5"]),
    PlugIcon: lineIcon(["M7 2v4M13 2v4M5 6h10v2a5 5 0 0 1-10 0Z", "M10 13v5"]),
    SlidersIcon: lineIcon(["M3 6h3M10 6h7M3 14h7M14 14h3", "M6 3v6M10 3v6M10 11v6M14 11v6"]),
    FeedbackIcon: lineIcon(["M4 4.5h12a1 1 0 0 1 1 1v7a1 1 0 0 1-1 1H9l-3.5 3v-3H4a1 1 0 0 1-1-1v-7a1 1 0 0 1 1-1Z", "M10 7v2.6M10 11.4h.01"]),
    MicIcon: lineIcon(["M7 5a3 3 0 0 1 6 0v5a3 3 0 0 1-6 0Z", "M4 9v1a6 6 0 0 0 12 0V9", "M10 16v3M7 19h6"]),
    GlobeIcon: lineIcon(["M10 3a7 7 0 1 0 0 14 7 7 0 0 0 0-14z", "M3 10h14", "M10 3c2 2.2 2.9 4.5 2.9 7S12 14.8 10 17c-2-2.2-2.9-4.5-2.9-7S8 5.2 10 3z"]),
    MemoryIcon: lineIcon(["M5 3h10v14H5Z", "M8 6h4M8 9h4M8 12h2"]),
    ArrowDownIcon: lineIcon(["M10 4v12", "M5 11l5 5 5-5"]),
    PinIcon: lineIcon(["M12.5 3l4.5 4.5-3 1.5-2.5 2.5.5 3.5-1.5 1.5L7 13 3.5 16.5", "M7 13l-3.5-3.5L5 8l3.5.5L11 6l1.5-3"]),
    UnreadIcon: lineIcon(["M10 3.5a4.5 4.5 0 0 0-4.5 4.5v3L4 13.5h12L14.5 11V8", "M8.3 16a1.8 1.8 0 0 0 3.4 0", "M15.5 3.2a1.6 1.6 0 1 1 0 3.2 1.6 1.6 0 0 1 0-3.2z"]),
    StarLineIcon: lineIcon(["M10 3l2.1 4.3 4.7.7-3.4 3.3.8 4.7L10 13.8 5.8 16l.8-4.7L3.2 8l4.7-.7z"]),
    HideIcon: lineIcon(["M3 3l14 14", "M8.6 5.2A7.6 7.6 0 0 1 10 5c4.5 0 7 5 7 5a12.6 12.6 0 0 1-2 2.6M12.2 14.5A6.8 6.8 0 0 1 10 15c-4.5 0-7-5-7-5a12.4 12.4 0 0 1 3-3.4", "M8.5 8.5a2 2 0 0 0 3 3"])
  };
  function el(tag, content = "", className = "") {
    const node = document.createElement(tag);
    node.textContent = content;
    node.className = className;
    return node;
  }
  function icon(name) {
    const make = ({ tag, props = {}, children = [] }) => {
      const node2 = document.createElementNS("http://www.w3.org/2000/svg", tag);
      for (const [key, value] of Object.entries(props)) if (key !== "key") node2.setAttribute(["viewBox", "preserveAspectRatio"].includes(key) ? key : key.replace(/[A-Z]/g, (x) => "-" + x.toLowerCase()), String(value));
      for (const child of children.flat()) if (child && typeof child === "object") node2.append(make(child));
      return node2;
    };
    const node = make(icons[name] || menuIcons[name]);
    node.classList.add("dri-glyph");
    if (name === "GlobeIcon") {
      node.setAttribute("width", "16");
      node.setAttribute("height", "16");
    }
    return node;
  }

  // upstream/motion.mjs
  var reducedMotion = () => window.matchMedia?.("(prefers-reduced-motion: reduce)").matches === true;
  function springEasing(stiffness, damping) {
    const w0 = Math.sqrt(stiffness);
    const zeta = damping / (2 * w0);
    const at = (t) => {
      if (zeta >= 1) return 1 - (1 + w0 * t) * Math.exp(-w0 * t);
      const wd = w0 * Math.sqrt(1 - zeta * zeta);
      return 1 - Math.exp(-zeta * w0 * t) * (Math.cos(wd * t) + zeta * w0 / wd * Math.sin(wd * t));
    };
    let end = 0.05;
    while (end < 2 && Math.abs(1 - at(end)) > 1e-3) end += 0.01;
    const points = Array.from({ length: 25 }, (_, index) => (index === 24 ? 1 : at(end * index / 24)).toFixed(4));
    return { duration: Math.round(end * 1e3), easing: `linear(${points.join(",")})`, stiffness, damping };
  }
  var SPRING_SHAPE = springEasing(400, 31.2);
  var SPRING_LIST = springEasing(484, 35.2);
  var SPRING_LEAD = springEasing(784, 48.2);
  var SPRING_TRAIL = springEasing(289, 29.2);
  var QUICK_EDGES = { lead: springEasing(900, 51), trail: springEasing(400, 34) };
  function liveSprings(apply) {
    const values = /* @__PURE__ */ new Map();
    let frame = 0;
    let last = 0;
    const read = () => Object.fromEntries([...values].map(([key, value]) => [key, value.x]));
    const step = (now) => {
      const dt = Math.min(0.5, Math.max(1e-3, (now - last) / 1e3));
      last = now;
      const steps = Math.ceil(dt * 240);
      const h = dt / steps;
      let moving = false;
      for (const value of values.values()) {
        for (let index = 0; index < steps; index += 1) {
          value.v += (-value.k * (value.x - value.to) - value.c * value.v) * h;
          value.x += value.v * h;
        }
        if (Math.abs(value.x - value.to) < 0.05 && Math.abs(value.v) < 1) {
          value.x = value.to;
          value.v = 0;
        } else moving = true;
      }
      apply(read());
      frame = moving ? requestAnimationFrame(step) : 0;
    };
    return {
      target: () => values.size ? Object.fromEntries([...values].map(([key, value]) => [key, value.to])) : null,
      set(targets, curves, jump) {
        for (const [key, to] of Object.entries(targets)) {
          const value = values.get(key);
          const { stiffness: k, damping: c } = curves[key];
          if (!value || jump) values.set(key, { x: to, v: 0, to, k, c });
          else Object.assign(value, { to, k, c });
        }
        if (jump) {
          cancelAnimationFrame(frame);
          frame = 0;
          apply(read());
          return;
        }
        if (!frame) {
          last = performance.now();
          frame = requestAnimationFrame(step);
        }
      },
      stop: () => cancelAnimationFrame(frame)
    };
  }

  // interaction-motion.mjs
  var groups = ".bt-seg,.bt-tabs,.bt-avedit-tabs,.bt-settings-nav,.bt-us-tabs,.bt-drop-list,.bt-palette-list,.pi-settings-segments";
  var selected = '[aria-pressed="true"],[aria-selected="true"],[aria-current="page"]';
  var menuTimers = /* @__PURE__ */ new WeakMap();
  function menuVisible(node, shown, { remove = false, immediate = false, delay: delay2 = 120 } = {}) {
    if (!shown && !immediate && node.hasAttribute("data-leaving") && menuTimers.has(node)) return;
    clearTimeout(menuTimers.get(node));
    menuTimers.delete(node);
    if (shown) {
      node.hidden = false;
      node.inert = false;
      delete node.dataset.leaving;
      return;
    }
    if (node.hidden || immediate || reducedMotion()) {
      remove ? node.remove() : node.hidden = true;
      delete node.dataset.leaving;
      return;
    }
    node.inert = true;
    node.dataset.leaving = "";
    menuTimers.set(node, setTimeout(() => {
      remove ? node.remove() : node.hidden = true;
      delete node.dataset.leaving;
      menuTimers.delete(node);
    }, delay2));
  }
  function leaveMenu(node, immediate = false) {
    if (node) menuVisible(node, false, { remove: true, immediate });
  }
  function createInteractionMotion(app) {
    const records = /* @__PURE__ */ new Map();
    let frame = 0, closed = false;
    const resize = new ResizeObserver(() => schedule(true));
    let resizeOnly = true;
    function keyOf(node) {
      if (node.dataset.motionKey) return node.dataset.motionKey;
      if (node.id) return node.id;
      const label5 = node.getAttribute("aria-label") || "", kind = [...node.classList].find((c) => /^(bt-seg|bt-tabs|bt-avedit-tabs|bt-settings-nav|bt-us-tabs|bt-drop-list|pi-settings-segments)$/.test(c));
      const page = node.matches(".bt-settings-nav") ? "" : node.closest("[data-page]")?.dataset.page || "", row3 = node.closest(".bt-set-row"), rowLabel = row3?.querySelector(".bt-set-copy")?.textContent || "";
      return kind + ":" + page + ":" + label5 + ":" + rowLabel;
    }
    function sync(jump = false) {
      if (closed) return;
      const seen = /* @__PURE__ */ new Set();
      for (const node of app.querySelectorAll(groups)) {
        if (!node.getClientRects().length) continue;
        const key = keyOf(node);
        seen.add(key);
        let record = records.get(key);
        const vertical = node.matches(".bt-settings-nav,.bt-drop-list,.bt-palette-list"), quick = node.matches(".bt-drop-list,.bt-palette-list");
        if (!record) {
          record = { node: null, thumb: null, axis: vertical ? "y" : "x" };
          record.paint = ({ start: start2, end: end2 }) => {
            record.position = { start: start2, end: end2 };
            const knob2 = record.thumb;
            if (!record.node?.isConnected || !knob2) return;
            knob2.style.transform = vertical ? `translateY(${start2}px)` : `translateX(${start2}px)`;
            knob2.style[vertical ? "height" : "width"] = Math.max(0, end2 - start2) + "px";
          };
          record.springs = liveSprings(record.paint);
          records.set(key, record);
        }
        const fresh = record.node !== node || record.thumb?.parentElement !== node;
        if (fresh) {
          if (record.node) resize.unobserve(record.node);
          record.node = node;
          resize.observe(node);
          record.thumb = [...node.children].find((c) => c.matches(".bt-thumb,.pi-segment-thumb"));
          if (!record.thumb) {
            record.thumb = document.createElement("span");
            record.thumb.className = "bt-thumb";
            record.thumb.setAttribute("aria-hidden", "true");
            node.prepend(record.thumb);
          }
          record.thumb.classList.add("bt-thumb");
          Object.assign(record.thumb.style, { left: vertical ? "" : "0px", top: vertical ? "0px" : "", transition: "opacity .14s ease" });
          if (record.position) record.paint(record.position);
        }
        const chosen = [...node.querySelectorAll(selected)].find((c) => c.closest(groups) === node && !c.hidden), knob = record.thumb;
        if (!chosen) {
          knob.dataset.hidden = "";
          continue;
        }
        const start = vertical ? chosen.offsetTop : chosen.offsetLeft, end = start + (vertical ? chosen.offsetHeight : chosen.offsetWidth), before = record.springs.target();
        if (before?.start === start && before?.end === end && !knob.hasAttribute("data-hidden")) {
          if (!node.hasAttribute("data-glide")) node.dataset.glide = "";
          continue;
        }
        const hidden = knob.hasAttribute("data-hidden");
        delete knob.dataset.hidden;
        const forward = !before || start >= before.start, lead = quick ? QUICK_EDGES.lead : SPRING_LEAD, trail = quick ? QUICK_EDGES.trail : SPRING_TRAIL;
        record.springs.set({ start, end }, forward ? { start: trail, end: lead } : { start: lead, end: trail }, !before || hidden || jump || reducedMotion());
        if (!node.hasAttribute("data-glide")) node.dataset.glide = "";
      }
      for (const [key, record] of records) if (!seen.has(key) && record.node) {
        resize.unobserve(record.node);
        record.springs.stop();
        records.delete(key);
      }
      if (records.size > 200) for (const [key, record] of records) {
        if (!record.node) records.delete(key);
        if (records.size <= 150) break;
      }
    }
    function schedule(jump = false) {
      resizeOnly = resizeOnly && jump;
      if (!frame && !closed) frame = requestAnimationFrame(() => {
        frame = 0;
        const value = resizeOnly;
        resizeOnly = true;
        sync(value);
      });
    }
    const observer = new MutationObserver(() => schedule(false));
    observer.observe(app, { subtree: true, childList: true, attributes: true, attributeFilter: ["aria-pressed", "aria-selected", "aria-current", "hidden"] });
    schedule(true);
    return { sync, dispose() {
      closed = true;
      cancelAnimationFrame(frame);
      observer.disconnect();
      resize.disconnect();
      for (const r of records.values()) r.springs.stop();
      records.clear();
      for (const node of app.querySelectorAll(".bt-menu")) {
        clearTimeout(menuTimers.get(node));
        menuTimers.delete(node);
      }
    } };
  }
  function createListMotion(list) {
    const animations = /* @__PURE__ */ new Set();
    let baseline = false;
    const top = (node) => node.getBoundingClientRect().top - list.getBoundingClientRect().top + list.scrollTop;
    const positions = () => new Map([...list.querySelectorAll("[data-id]")].filter((n) => n.getClientRects().length).map((n) => [n.dataset.id, top(n)]));
    return { before: positions, after(before) {
      const moving = baseline && !reducedMotion();
      baseline = true;
      if (!moving) return;
      for (const node of list.querySelectorAll("[data-id]")) {
        if (!node.getClientRects().length) continue;
        const old = before.get(node.dataset.id);
        let animation;
        if (old === void 0) animation = node.animate([{ opacity: 0, filter: "blur(4px)" }, { opacity: 1, filter: "blur(0)" }], { duration: 180, easing: "ease-out" });
        else if (Math.abs(old - top(node)) > 0.5) animation = node.animate([{ transform: `translateY(${old - top(node)}px)` }, { transform: "none" }], { duration: SPRING_LIST.duration, easing: SPRING_LIST.easing });
        if (animation) {
          animation.id = "bt-list-flip";
          animations.add(animation);
          animation.finished.then(() => animations.delete(animation), () => animations.delete(animation));
        }
      }
    }, dispose() {
      for (const animation of animations) animation.cancel();
      animations.clear();
    } };
  }
  function morphWidth(node, mutate, from = node.getBoundingClientRect().width) {
    for (const a of node.getAnimations()) if (a.id === "bt-morph") a.cancel();
    mutate();
    const to = node.getBoundingClientRect().width;
    if (from > 0 && to > 0 && Math.abs(from - to) >= 1 && !reducedMotion()) node.animate([{ width: from + "px" }, { width: to + "px" }], { id: "bt-morph", duration: SPRING_SHAPE.duration, easing: SPRING_SHAPE.easing });
  }
  function morphHeight(node, mutate) {
    const from = node.getBoundingClientRect().height;
    for (const animation of node.getAnimations()) if (animation.id === "bt-morph") animation.cancel();
    mutate();
    const to = node.offsetHeight;
    if (from > 0 && to > 0 && Math.abs(from - to) >= 1 && !reducedMotion()) {
      node.dataset.morph = "";
      const animation = node.animate([{ height: from + "px" }, { height: to + "px" }], { id: "bt-morph", duration: SPRING_SHAPE.duration, easing: SPRING_SHAPE.easing });
      const finish = () => {
        if (!node.getAnimations().some((other) => other.id === "bt-morph" && other !== animation)) delete node.dataset.morph;
      };
      animation.finished.then(finish, finish);
    }
  }
  function aboutContent(text, { open = false, onToggle = () => {
  } } = {}) {
    const wrap = document.createElement("div"), body = document.createElement("div");
    body.className = "bt-about";
    body.textContent = text;
    body.toggleAttribute("data-open", open);
    wrap.append(body);
    if (String(text).length > 240 || String(text).split("\n").length > 5) {
      const more = document.createElement("button");
      more.type = "button";
      more.className = "bt-more";
      more.textContent = open ? "收起" : "显示更多";
      more.setAttribute("aria-expanded", String(open));
      more.onclick = () => {
        morphHeight(body, () => {
          const open2 = !body.hasAttribute("data-open");
          body.toggleAttribute("data-open", open2);
          more.textContent = open2 ? "收起" : "显示更多";
          more.setAttribute("aria-expanded", String(open2));
          onToggle(open2);
        });
      };
      wrap.append(more);
    }
    return wrap;
  }

  // 文件、表格和图表通过同一个宿主导出入口保存。
  function download(name, text, type) {
    return window.pluginBridge.invoke("drifox.export", {name, text});
  }

  // speech-capture.mjs
  function waveBytes(samples, rate = 16e3) {
    const bytes = new Uint8Array(44 + samples.length * 2);
    const view = new DataView(bytes.buffer);
    const ascii = (at, text) => {
      for (let index = 0; index < text.length; index += 1) bytes[at + index] = text.charCodeAt(index);
    };
    ascii(0, "RIFF");
    view.setUint32(4, 36 + samples.length * 2, true);
    ascii(8, "WAVEfmt ");
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true);
    view.setUint16(22, 1, true);
    view.setUint32(24, rate, true);
    view.setUint32(28, rate * 2, true);
    view.setUint16(32, 2, true);
    view.setUint16(34, 16, true);
    ascii(36, "data");
    view.setUint32(40, samples.length * 2, true);
    samples.forEach((sample, index) => {
      const value = Math.max(-1, Math.min(1, sample));
      view.setInt16(44 + index * 2, value < 0 ? Math.round(value * 32768) : Math.round(value * 32767), true);
    });
    return bytes;
  }
  function base64Of(bytes) {
    let text = "";
    for (let index = 0; index < bytes.length; index += 32768) text += String.fromCharCode(...bytes.subarray(index, index + 32768));
    return btoa(text);
  }
  var captureError = (kind, cause) => Object.assign(new Error(kind), { kind, cause });
  async function openCapture({ deviceId = typeof localStorage === "undefined" ? "" : localStorage.getItem("pi-bot.microphone") || "" } = {}) {
    const devices = navigator.mediaDevices;
    if (!devices?.getUserMedia || typeof MediaRecorder === "undefined") throw captureError("unavailable");
    let stream;
    try {
      stream = await devices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, ...deviceId ? { deviceId: { exact: deviceId } } : {} }, video: false });
    } catch (error) {
      throw captureError(error?.name === "NotAllowedError" ? "blocked" : ["NotFoundError", "OverconstrainedError"].includes(error?.name) ? "missing" : "failed", error);
    }
    let audio, recorder, analyser;
    try {
      audio = new AudioContext();
      await audio.resume();
      analyser = audio.createAnalyser();
      analyser.fftSize = 512;
      audio.createMediaStreamSource(stream).connect(analyser);
      recorder = new MediaRecorder(stream);
    } catch (error) {
      stream.getTracks().forEach((track) => track.stop());
      if (audio) void audio.close().catch(() => {
      });
      throw captureError("failed", error);
    }
    const frame = new Float32Array(analyser.fftSize);
    const chunks = [];
    recorder.ondataavailable = (event) => {
      if (event.data.size > 0) chunks.push(event.data);
    };
    try {
      recorder.start();
    } catch (error) {
      stream.getTracks().forEach((track) => track.stop());
      void audio.close().catch(() => {
      });
      throw captureError("failed", error);
    }
    let closed = false;
    const close = () => {
      if (closed) return;
      closed = true;
      if (recorder.state !== "inactive") recorder.stop();
      stream.getTracks().forEach((track) => track.stop());
      void audio.close().catch(() => {
      });
    };
    return {
      echoCancellation: stream.getAudioTracks?.()[0]?.getSettings?.().echoCancellation === true,
      level() {
        if (closed) return 0;
        analyser.getFloatTimeDomainData(frame);
        let sum = 0;
        for (const sample of frame) sum += sample * sample;
        return Math.min(1, Math.sqrt(sum / frame.length) * 4);
      },
      cancel: close,
      async finish(maxSeconds) {
        if (closed || recorder.state === "inactive") {
          close();
          return null;
        }
        try {
          await new Promise((resolve2) => {
            recorder.onstop = resolve2;
            recorder.stop();
          });
          stream.getTracks().forEach((track) => track.stop());
          const blob = new Blob(chunks, { type: recorder.mimeType });
          if (blob.size === 0) return null;
          const decoded = await audio.decodeAudioData(await blob.arrayBuffer());
          const length = Math.max(1, Math.floor(Math.min(decoded.duration, maxSeconds) * 16e3));
          const offline = new OfflineAudioContext(1, length, 16e3);
          const source = offline.createBufferSource();
          source.buffer = decoded;
          source.connect(offline.destination);
          source.start();
          return waveBytes((await offline.startRendering()).getChannelData(0));
        } finally {
          close();
        }
      }
    };
  }
  function turnDetector({ loud = 0.12, quiet = 0.06, quietMs = 1200 } = {}) {
    let spoke = false, quietSince = null, lastText = "", textAt = null;
    const levels = [];
    return (level, now, transcript = "") => {
      level = Math.max(0, Math.min(1, Number(level) || 0));
      const text = String(transcript || "").trim();
      if (text && text !== lastText) {
        lastText = text;
        textAt = now;
        spoke = true;
        quietSince = null;
        levels.length = 0;
      }
      levels.push([now, level]);
      while (levels.length && now - levels[0][0] > 900) levels.shift();
      if (level >= loud) {
        spoke = true;
        quietSince = null;
      } else if (spoke && level < quiet) quietSince ??= now;
      else quietSince = null;
      if (!spoke) return "waiting";
      if (quietSince !== null && now - quietSince >= quietMs) return "done";
      if (textAt !== null) {
        const stable = now - textAt;
        if (stable >= Math.max(1600, quietMs) && level < loud) return "done";
        if (stable >= Math.max(2800, quietMs) && levels.length > 1 && now - levels[0][0] >= 700) {
          const values = levels.map((v) => v[1]), peak = Math.max(...values), floor = Math.min(...values);
          if (peak - floor <= Math.max(0.018, peak * 0.12)) return "done";
        }
      }
      return "speech";
    };
  }

  // attachment-upload.mjs
  async function uploadFile(call, file, progress = () => {
  }, cancelled = () => false) {
    const upload = await call("team.attachment.upload", { action: "begin", name: file.name, size: file.size, mimeType: file.type });
    try {
      let offset = 0;
      for (let start = 0; start < file.size; start += 36e3) {
        if (cancelled()) throw Error("已取消文件上传。");
        const chunk = base64Of(new Uint8Array(await file.slice(start, start + 36e3).arrayBuffer()));
        await call("team.attachment.upload", { action: "chunk", id: upload.id, offset, chunk });
        offset += chunk.length;
        progress(Math.round(Math.min(file.size, start + 36e3) / file.size * 100));
      }
      if (cancelled()) throw Error("已取消文件上传。");
      return await call("team.attachment.upload", { action: "finish", id: upload.id });
    } catch (error) {
      await call("team.attachment.upload", { action: "cancel", id: upload.id }).catch(() => {
      });
      throw error;
    }
  }

  // attachment-policy.mjs
  var MAX_IMAGE_BYTES = 20 * 1024 * 1024;
  var MAX_IMAGES = 20;
  var MAX_MESSAGE_IMAGE_BYTES = 200 * 1024 * 1024;
  var imageFile = (file) => file?.kind === "image" || /\.(png|jpe?g|webp|gif)$/i.test(file?.name || file?.path || "") || /^image\/(png|jpeg|webp|gif)$/i.test(file?.mimeType || file?.type || "");
  function checkAttachmentBatch(existing, files) {
    for (const file of files) if (!Number.isSafeInteger(file.size) || file.size < 0) throw Error("文件大小无效。");
    const images = [...existing, ...files].filter(imageFile);
    if (images.length > MAX_IMAGES) throw Error("每条消息最多附加 20 张图片。");
    if (images.some((file) => file.size > MAX_IMAGE_BYTES)) throw Error("单张图片最多 20 MB。");
    if (images.reduce((sum, file) => sum + (file.size || 0), 0) > MAX_MESSAGE_IMAGE_BYTES) throw Error("每条消息的图片合计最多 200 MB。");
  }

  // attachment-composer.mjs
  var localDraft = /* @__PURE__ */ new WeakMap();
  var localPreviews = /* @__PURE__ */ new Map();
  var attachmentDraftInfo = (file) => localDraft.get(file);
  var attachmentLocalPreview = (file) => localPreviews.get(file.path)?.previewUrl || localPreviews.get(file.sourcePath)?.previewUrl;
  function releaseAttachmentDraft(file) {
    const info = localDraft.get(file);
    if (info?.previewUrl) URL.revokeObjectURL(info.previewUrl);
    if (localPreviews.get(file.path) === info) localPreviews.delete(file.path);
    localDraft.delete(file);
  }
  function clipboardFiles(data) {
    const files = Array.from(data?.files || []);
    if (!files.length) for (const item of Array.from(data?.items || [])) {
      if (item.kind === "file") {
        const file = item.getAsFile();
        if (file) files.push(file);
      }
    }
    return files;
  }
  function createAttachmentComposer({ input: input3, picker, call, getTarget, getAttachments, add, notice, onBusy, onChange = () => {
  }, dropTarget = input3 }) {
    let closed = false, queue = Promise.resolve();
    const pending = /* @__PURE__ */ new Map(), owned = /* @__PURE__ */ new Set();
    const currentBusy = () => Boolean(pending.get(getTarget()));
    function changed() {
      if (!closed) onBusy(currentBusy() || getAttachments().some((file) => localDraft.get(file)?.error));
    }
    async function enqueue(files) {
      const target = getTarget();
      if (closed || !target || !files.length) return;
      try {
        checkAttachmentBatch(getAttachments(), files);
      } catch (error) {
        notice(error.message);
        return;
      }
      const list = getAttachments(), items = files.map((file) => {
        const item = { path: "", name: file.name, size: file.size, kind: imageFile(file) ? "image" : "file", mimeType: file.type };
        localDraft.set(item, { file, uploading: true, progress: 0, previewUrl: imageFile(file) ? URL.createObjectURL(file) : "" });
        owned.add(item);
        return item;
      });
      pending.set(target, (pending.get(target) || 0) + 1);
      for (const item of items) add(item);
      changed();
      const active2 = () => !closed && getTarget() === target;
      const task = queue.catch(() => {
      }).then(async () => {
        if (!active2()) return;
        for (const item of items) {
          if (!active2()) return;
          if (!list.includes(item)) continue;
          const info = localDraft.get(item);
          if (!info) continue;
          try {
            const uploaded = await uploadFile(call, info.file, (n) => {
              info.progress = n;
              if (active2()) onChange();
            }, () => !active2() || !list.includes(item));
            if (!active2() || !list.includes(item)) continue;
            Object.assign(item, uploaded);
            info.uploading = false;
            info.file = null;
            delete info.error;
            if (info.previewUrl) {
              localPreviews.set(item.path, info);
              while (localPreviews.size > 40) {
                const [path, old] = localPreviews.entries().next().value;
                URL.revokeObjectURL(old.previewUrl);
                old.previewUrl = "";
                localPreviews.delete(path);
              }
            }
            onChange();
          } catch (error) {
            if (active2() && list.includes(item)) {
              info.uploading = false;
              info.error = error.message || "添加失败";
              onChange();
            }
          }
        }
        if (active2()) input3.focus();
      });
      queue = task;
      try {
        await task;
      } finally {
        if (!active2()) {
          for (const item of items) if (!item.path) {
            const index = list.indexOf(item);
            if (index >= 0) list.splice(index, 1);
            releaseAttachmentDraft(item);
            owned.delete(item);
          }
        }
        const left = (pending.get(target) || 1) - 1;
        if (left) pending.set(target, left);
        else pending.delete(target);
        if (!closed) {
          onChange();
          changed();
        }
      }
    }
    const paste = (event) => {
      const data = event.clipboardData, files = clipboardFiles(data);
      if (!files.length) return;
      if (data.getData("text/plain") && Array.from(data.types || []).includes("text/html") && files.every((file) => file.type.startsWith("image/"))) return;
      event.preventDefault();
      event.stopPropagation();
      void enqueue(files);
    };
    const choose2 = () => {
      const files = Array.from(picker.files || []);
      picker.value = "";
      void enqueue(files);
    };
    const drop = (event) => {
      const files = clipboardFiles(event.dataTransfer);
      if (!files.length) return;
      event.preventDefault();
      void enqueue(files);
    };
    const over = (event) => {
      if (Array.from(event.dataTransfer?.types || []).includes("Files")) event.preventDefault();
    };
    input3.addEventListener("paste", paste);
    picker.addEventListener("change", choose2);
    dropTarget.addEventListener("drop", drop);
    dropTarget.addEventListener("dragover", over);
    return { get busy() {
      return currentBusy() || getAttachments().some((file) => !file.path || localDraft.get(file)?.error);
    }, sync: changed, retry(item) {
      const info = localDraft.get(item);
      if (!info || info.uploading) return;
      const list = getAttachments(), index = list.indexOf(item);
      if (index < 0) return;
      list.splice(index, 1);
      releaseAttachmentDraft(item);
      owned.delete(item);
      void enqueue([info.file]);
    }, dispose() {
      closed = true;
      input3.removeEventListener("paste", paste);
      picker.removeEventListener("change", choose2);
      dropTarget.removeEventListener("drop", drop);
      dropTarget.removeEventListener("dragover", over);
      pending.clear();
      for (const item of owned) releaseAttachmentDraft(item);
      owned.clear();
    } };
  }

  // attachment-cards.mjs
  var sizeText = (n) => n >= 1024 * 1024 ? (n / 1024 / 1024).toFixed(1) + " MB" : n >= 1024 ? (n / 1024).toFixed(1) + " KB" : (n || 0) + " B";
  function attachmentCard(file, { remove, retry } = {}) {
    const info = attachmentDraftInfo(file), image = file.kind === "image", card2 = el("div", "", "draft-chip pi-attachment-card");
    card2.title = file.name;
    const preview = el("div", "", "pi-attachment-media");
    if (image && info?.previewUrl) {
      const img = el("img");
      img.src = info.previewUrl;
      img.alt = file.name;
      preview.append(img);
    } else {
      preview.append(icon("FileIcon"), el("span", file.name || "文件", "pi-attachment-name"));
    }
    const status = el("div", info?.error ? "添加失败" : info?.uploading ? "正在添加 · " + info.progress + "%" : sizeText(file.size), "pi-attachment-size");
    status.setAttribute("role", "status");
    const foot = el("div", "", "pi-attachment-kind");
    foot.append(icon(image ? "ImageIcon" : "FileIcon"), el("span", image ? "IMAGE" : /\.(mp3|wav|m4a|ogg|flac|aac|opus)$/i.test(file.name) ? "AUDIO" : /\.(mp4|mov|webm|mkv|avi)$/i.test(file.name) ? "VIDEO" : "FILE"));
    card2.append(preview, status, foot);
    card2.setAttribute("aria-busy", String(info?.uploading === true));
    if (info?.error) {
      card2.dataset.error = "";
      status.title = info.error;
      const button4 = el("button", "重试", "pi-attachment-retry");
      button4.type = "button";
      button4.onclick = retry;
      card2.append(button4);
    }
    const close = el("button", "", "pi-attachment-remove");
    close.type = "button";
    close.setAttribute("aria-label", "移除 " + (file.name || "文件"));
    close.title = "移除文件";
    close.append(icon("CloseIcon"));
    close.onclick = remove;
    card2.append(close);
    return card2;
  }

  // message-attachments.mjs
  function createMessageAttachments({ host, call }) {
    const cache = /* @__PURE__ */ new Map(), pending = /* @__PURE__ */ new Map(), queue = [];
    let active2 = 0, closed = false, viewer = null, observer;
    const callbacks = /* @__PURE__ */ new WeakMap(), observed = /* @__PURE__ */ new Set();
    function close() {
      if (!viewer) return;
      viewer.close();
      viewer.remove();
      viewer = null;
    }
    function expand(src, name) {
      close();
      viewer = el("dialog", "", "pi-image-dialog");
      viewer.setAttribute("aria-label", "图片预览：" + name);
      const head = el("header"), label5 = el("span", name), exit = el("button", "", "bt-round");
      exit.type = "button";
      exit.setAttribute("aria-label", "关闭图片预览");
      exit.append(icon("CloseIcon"));
      exit.onclick = close;
      head.append(label5, exit);
      const image = el("img");
      image.src = src;
      image.alt = name;
      viewer.append(head, image);
      viewer.addEventListener("click", (event) => {
        if (event.target === viewer) close();
      });
      viewer.addEventListener("cancel", (event) => {
        event.preventDefault();
        close();
      });
      host.append(viewer);
      viewer.showModal();
    }
    async function load(key, context) {
      if (cache.has(key)) {
        const value = cache.get(key);
        cache.delete(key);
        cache.set(key, value);
        return value;
      }
      if (pending.has(key)) return pending.get(key);
      const result = new Promise((resolve2, reject) => {
        queue.push({ context, key, resolve: resolve2, reject });
        drain();
      });
      pending.set(key, result);
      return result;
    }
    function drain() {
      while (!closed && active2 < 2 && queue.length) {
        const task = queue.shift();
        active2++;
        Promise.resolve().then(() => call("team.attachment.preview", task.context)).then((result) => {
          if (closed) return task.resolve(null);
          if (typeof result?.dataUrl !== "string" || !/^data:image\/(png|jpeg|webp|gif);base64,[A-Za-z0-9+/=]+$/.test(result.dataUrl)) throw Error("无法显示图片预览。");
          cache.set(task.key, result.dataUrl);
          let size = 0;
          for (const value of cache.values()) size += value.length;
          while (cache.size > 1 && (cache.size > 40 || size > 32 * 1024 * 1024)) {
            const [key, value] = cache.entries().next().value;
            size -= value.length;
            cache.delete(key);
          }
          task.resolve(result.dataUrl);
        }).catch(task.reject).finally(() => {
          pending.delete(task.key);
          active2--;
          drain();
        });
      }
    }
    if (typeof IntersectionObserver !== "undefined") observer = new IntersectionObserver((entries) => {
      for (const entry of entries) if (entry.isIntersecting) {
        observer.unobserve(entry.target);
        observed.delete(entry.target);
        callbacks.get(entry.target)?.();
      }
    }, { rootMargin: "200px" });
    function append(target, line, selection) {
      for (const node of observed) if (!node.isConnected) {
        observer.unobserve(node);
        observed.delete(node);
      }
      const gallery = el("div", "", "pi-message-gallery");
      for (const [index, file] of (line.attachments || []).entries()) {
        const name = file.name || "图片", row3 = el("div", "", "message-attachment");
        if (/\.(png|jpe?g|webp|gif)$/i.test(file.path || file.name || "")) {
          const button4 = el("button", "", "pi-message-image"), image = el("img", "", "attachment-preview"), hint = el("span", "正在载入图片…", "pi-image-hint"), zoom = el("span", "", "pi-image-expand");
          zoom.append(icon("ExpandIcon"));
          button4.type = "button";
          button4.setAttribute("aria-label", "查看图片：" + name);
          button4.title = "点击放大 " + name;
          image.alt = name;
          zoom.setAttribute("aria-hidden", "true");
          button4.append(image, hint, zoom);
          row3.append(button4);
          gallery.append(row3);
          const context = { ...line.attachmentJobId ? { jobId: line.attachmentJobId } : selection.kind === "room" ? { roomId: selection.id } : { botId: selection.id }, lineId: line.id, index }, key = JSON.stringify([context, file.path, file.size]);
          let source = "", loading = false;
          const paint = (src) => {
            source = src;
            image.src = src;
            image.onload = () => {
              hint.hidden = true;
              button4.dataset.ready = "";
              button4.removeAttribute("aria-busy");
            };
            image.onerror = () => {
              source = "";
              image.removeAttribute("src");
              delete button4.dataset.ready;
              hint.hidden = false;
              hint.textContent = "图片无法显示，点击重试";
              button4.removeAttribute("aria-busy");
              cache.delete(key);
            };
          };
          const start = async () => {
            if (closed || loading || source) return;
            loading = true;
            hint.textContent = "正在载入图片…";
            button4.setAttribute("aria-busy", "true");
            try {
              const src = await load(key, context);
              if (src && !closed && button4.isConnected) paint(src);
            } catch (error) {
              if (!closed && button4.isConnected) {
                hint.textContent = "图片不可用，点击重试";
                button4.title = error.message;
                button4.removeAttribute("aria-busy");
              }
            } finally {
              loading = false;
            }
          };
          button4.onclick = () => source ? expand(source, name) : start();
          const local = attachmentLocalPreview(file);
          if (local) paint(local);
          else if (cache.has(key)) paint(cache.get(key));
          else if (observer) {
            callbacks.set(button4, start);
            observed.add(button4);
            observer.observe(button4);
          } else queueMicrotask(start);
        } else {
          const button4 = el("button", file.name || file.path, "soft-button");
          button4.type = "button";
          button4.title = "复制文件路径";
          button4.onclick = () => window.driCopy(file.path).catch(() => {
          });
          row3.append(button4);
          gallery.append(row3);
        }
      }
      if (gallery.childNodes.length) target.append(gallery);
    }
    return { append, close, dispose() {
      closed = true;
      close();
      observer?.disconnect();
      observed.clear();
      for (const task of queue.splice(0)) task.resolve(null);
      cache.clear();
      pending.clear();
    } };
  }

  // tool-record.mjs
  var names = { list: "列出文件", scan_repo: "扫描仓库", multi_edit: "批量编辑", webfetch: "读取网页", websearch: "搜索网页", list_files: "列出文件", create_file: "新建文件", ask_user: "提问", ask_form: "表单", bash: "执行命令", shell: "执行命令", powershell: "执行命令", exec_command: "执行命令", read: "读取文件", read_file: "读取文件", write: "写入文件", write_file: "写入文件", edit: "编辑文件", edit_file: "编辑文件", apply_patch: "修改文件", glob: "查找文件", grep: "搜索内容", web_search: "搜索网页", web_fetch: "读取网页" };
  var failed = /* @__PURE__ */ new Set(["error", "failed", "failure", "rejected"]);
  var done = /* @__PURE__ */ new Set(["completed", "success", "done"]);
  var running = /* @__PURE__ */ new Set(["running", "pending", "waiting", "launching", "started"]);
  var clip = (value) => String(value ?? "").slice(0, 16e3);
  function decode(value) {
    for (let i = 0; i < 4 && typeof value === "string"; i++) {
      try {
        const parsed = JSON.parse(value);
        if (parsed === value) break;
        value = parsed;
      } catch {
        break;
      }
    }
    return value;
  }
  function describeTool(event) {
    const raw = typeof event.detail === "string" ? event.detail : JSON.stringify(event.detail ?? ""), root = decode(raw), parts = [], paths = /* @__PURE__ */ new Set();
    let exitCode, hasError = false, budget = 100;
    const add = (label6, value) => {
      const text = clip(value).trim();
      if (text && !parts.some((p) => p.label === label6 && p.text === text)) parts.push({ label: label6, text });
    };
    function visit(value, depth = 0) {
      if (depth > 6 || budget-- <= 0) return;
      value = decode(value);
      if (typeof value === "string") {
        add("输出", value);
        return;
      }
      if (Array.isArray(value)) {
        for (const item of value.slice(0, 30)) visit(item, depth + 1);
        return;
      }
      if (!value || typeof value !== "object") return;
      if (value.isError === true || value.ok === false || value.success === false) hasError = true;
      if (typeof value.exitCode === "number") {
        exitCode = value.exitCode;
        if (exitCode !== 0) hasError = true;
      }
      if (typeof value.path === "string") paths.add(value.path);
      let recognized = false;
      for (const [field5, label6] of [["stdout", "输出"], ["stderr", "错误／警告"], ["error", "错误"], ["message", "说明"]]) if (typeof value[field5] === "string" && value[field5].trim()) {
        add(label6, value[field5]);
        recognized = true;
        if (field5 === "error") hasError = true;
      }
      for (const field5 of ["text", "content", "output", "result", "details"]) if (value[field5] !== void 0) {
        visit(value[field5], depth + 1);
        recognized = true;
      }
      if (!recognized && exitCode === void 0 && !value.path) add("返回数据", JSON.stringify(value, null, 2));
    }
    visit(root);
    const status = hasError || failed.has(event.status) ? "failed" : done.has(event.status) ? "completed" : running.has(event.status) ? "running" : event.status === "aborted" || event.status === "cancelled" ? "cancelled" : "unknown";
    const label5 = event.status === "waiting" ? "待确认" : { failed: "失败", completed: "已完成", running: "进行中", cancelled: "已停止", unknown: "状态未确认" }[status];
    const name = String(event.name || "工具"), title = names[name.toLowerCase()] || name;
    const summary = [...paths].slice(0, 1).concat(exitCode !== void 0 ? ["退出码 " + exitCode] : []).join(" · ") || parts[0]?.text.split(/\r?\n/).find((s) => s.trim()) || "暂无输出";
    return { name, title, status, label: label5, summary: summary.slice(0, 160), parts, raw, paths: [...paths], exitCode };
  }
  function toolRecord(line, expanded) {
    const tools2 = el("details", "", "thinking-block pi-tool-record");
    tools2.dataset.key = line.id + ":tools";
    tools2.open = expanded.has(tools2.dataset.key);
    const last = line.toolEvents.at(-1), title = names[last.name] || last.name || "工具";
    const count = line.toolEvents.length;
    const failures = line.toolEvents.filter(e => failed.has(e.status)).length;
    const pending = line.toolEvents.some(e => running.has(e.status));
    const stopped = line.toolEvents.some(e => ["cancelled","aborted"].includes(e.status));
    const complete = line.toolEvents.every(e => done.has(e.status));
    const status = pending ? (last.status === "waiting" ? "待确认" : "进行中") : stopped ? "已停止" : failures ? failures + " 次失败" : complete ? "已完成" : "工具记录";
    tools2.dataset.outcome = pending ? "running" : failures ? "failed" : complete ? "completed" : "";
    tools2.append(el("summary", (count > 1 ? count + " 次调用 · " : "") + title + " · " + (line.toolStop || status)));
    const list = el("div", "", "pi-tool-list");
    for (const [index, event] of line.toolEvents.entries()) {
      const info = describeTool(event), entry = el("details", "", "pi-tool-step"), summary = el("summary"), body = el("div", "", "pi-tool-body");
      entry.dataset.key = line.id + ":tool:" + index;
      entry.dataset.status = info.status;
      entry.open = expanded.has(entry.dataset.key);
      const state = el("span", info.label, "pi-tool-state");
      summary.append(icon("ChevronRightIcon"), el("span", info.title, "pi-tool-title"), el("span", info.summary, "pi-tool-preview"), state);
      summary.title = info.title + " · " + info.label + " · " + info.summary;
      body.append(el("div", "工具：" + info.name, "pi-tool-name"));
      if (info.parts.length) for (const part of info.parts) {
        const section2 = el("section");
        section2.append(el("div", part.label, "pi-tool-label"), el("pre", part.text));
        body.append(section2);
      }
      else body.append(el("p", info.status === "running" ? "正在等待工具返回。" : "没有保存可显示的输出。"));
      const raw = el("details", "", "pi-tool-raw");
      raw.dataset.key = entry.dataset.key + ":raw";
      raw.append(el("summary", "原始记录"));
      let loaded = false;
      const loadRaw = () => {
        if (raw.open && !loaded) {
          loaded = true;
          raw.append(el("pre", info.raw));
        }
      };
      raw.addEventListener("toggle", loadRaw);
      raw.open = expanded.has(raw.dataset.key);
      loadRaw();
      if (event.previewId) {
        const output = el("details", "", "pi-tool-raw");
        output.append(el("summary", "查看本次返回内容"));
        output.addEventListener("toggle", async () => {
          if (!output.open || output.childElementCount > 1) return;
          const pre = el("pre", "读取中…");
          output.append(pre);
          try {
            const text = await window.pluginBridge.invoke("drifox.output", {id:event.previewId});
            pre.textContent = text === null ? "临时记录已释放" : text || "（空结果）";
          } catch (error) { pre.textContent = error.message; }
        });
        body.append(output);
      } else body.append(raw);
      entry.append(summary, body);
      list.append(entry);
    }
    tools2.append(list);
    return tools2;
  }

  // working-status.mjs
  var active = /* @__PURE__ */ new Set(["queued", "launching", "running", "waiting", "waiting_teammates"]);
  var isWorkingStatus = (status) => active.has(status);
  function workingJobs(state, selection) {
    return state.jobs.filter((job) => isWorkingStatus(job.status) && (selection?.kind === "room" ? job.roomId === selection.id : selection?.kind === "bot" && job.botId === selection.id && !job.roomId));
  }
  var tools = { read: "正在读取文件", read_file: "正在读取文件", write: "正在写入文件", write_file: "正在写入文件", edit: "正在修改文件", apply_patch: "正在修改文件", bash: "正在执行命令", shell: "正在执行命令", exec_command: "正在执行命令", web_search: "正在搜索资料", websearch: "正在搜索资料", webfetch: "正在读取网页", list: "正在列出文件", scan_repo: "正在扫描仓库", grep: "正在搜索内容", message_bot: "正在联系队友" };
  function workingLabel(job) {
    if (job.status === "waiting") return "等待你的批准";
    if (job.status === "waiting_teammates") return "等待队友交回结果";
    if (job.status === "queued") return "正在排队";
    if (job.status === "launching") return "正在准备";
    const phases = { summarizing: "正在汇总成员结果", planning: "正在安排分工", thinking: "正在仔细思考", reasoning: "正在仔细思考", compacting: "正在整理上下文", recovering: "正在恢复会话", retrying: "正在等待重试", "waiting-subagents": "正在等待子任务" };
    if (phases[job.activityPhase]) return phases[job.activityPhase];
    if (job.currentTool && ["running", "pending", "waiting"].includes(job.currentToolStatus)) return tools[job.currentTool.toLowerCase()] || "正在调用工具";
    if (job.progress) return "正在回复";
    return "正在处理";
  }
  function createWorkingStatus({ transcript, avatar: avatar2 }) {
    const node = el("div", "", "pi-working-status");
    node.setAttribute("role", "status");
    let key = "";
    return { update(state, selection, { pending = false, liveProgress = () => "" } = {}) {
      const room = selection?.kind === "room" ? state.rooms.find((r) => r.id === selection.id) : null;
      if (state.waiting?.includes(selection?.id)) {
        node.remove();
        return;
      }
      const log = room?.log || state.bots.find(b => b.id === selection?.id)?.chat || [];
      const jobs = workingJobs(state, selection).flatMap(job => {
        if (!job.persisted || !job.userId) return [job];
        const start = log.findLastIndex(row => row.id === job.userId);
        if (start < 0) return [job];
        const live = log.slice(start + 1).filter(row => row.progress && row.botId && !row.assignments);
        return live.length ? live.map(row => {
          const tool = row.toolEvents?.at(-1);
          return {...job, botId:row.botId, progress:row.text || "…", currentTool:tool?.name,
            currentToolStatus:tool?.status, activityPhase:row.kind === "plan" ? "planning" :
              row.kind === "summary" ? "summarizing" : ""};
        }) : [job];
      });
      const rank2 = { waiting: 0, running: 1, launching: 2, queued: 3, waiting_teammates: 4 }, seen = /* @__PURE__ */ new Set();
      const rows = jobs.sort((a, b) => rank2[a.status] - rank2[b.status]).filter((j) => {
        if (seen.has(j.botId)) return false;
        seen.add(j.botId);
        return true;
      }).map((job) => ({ bot: state.bots.find((b) => b.id === job.botId), job })).filter((r) => r.bot);
      if ((room?.planning || room?.pendingMessages) && !rows.some((r) => r.bot.id === room.adminId)) {
        const admin = state.bots.find((b) => b.id === room.adminId);
        if (admin) rows.unshift({ bot: admin, job: { status: room.planning ? "running" : "queued", activityPhase: room.planning ? "planning" : "" } });
      }
      if (!room && !rows.length) {
        const bot = state.bots.find((b) => b.id === selection?.id);
        if (bot?.planning) rows.push({ bot, job: { status: "running", activityPhase: "planning" } });
      }
      if (!room && !rows.length && pending) {
        const bot = state.bots.find((b) => b.id === selection?.id);
        if (bot) rows.push({ bot, job: { status: "queued" } });
      }
      const next = JSON.stringify(rows.map((r) => [r.bot.id, r.bot.avatar, r.bot.color, r.bot.name, workingLabel({ ...r.job, progress: liveProgress(r.job) || r.job.progress })]));
      if (next !== key) {
        key = next;
        node.replaceChildren();
        for (const row3 of rows) {
          const line = el("div", "", "pi-working-line"), label5 = workingLabel({ ...row3.job, progress: liveProgress(row3.job) || row3.job.progress });
          line.append(avatar2(row3.bot, 28, false, false), el("span", (room || row3.bot.id !== selection?.id ? row3.bot.name + " · " : "") + label5, "pi-working-label"));
          line.title = label5 + (row3.job.currentTool ? " · " + row3.job.currentTool : "");
          node.append(line);
        }
      }
      if (rows.length) { if (transcript.lastChild !== node) transcript.append(node); }
      else node.remove();
    }, dispose() {
      node.remove();
    } };
  }

  // voice-view.mjs
  function createVoiceView({ host, getTarget, getState, avatar: avatar2, cluster, onPause, onClose, onSetup }) {
    const pane = el("section", "", "pi-call"), bar = el("div", "", "pi-call-bar"), face = el("span", "", "pi-call-avatar"), info = el("div", "", "pi-call-info"), name = el("strong"), status = el("span", "", "pi-call-status"), wave = el("span", "", "pi-call-wave"), body = el("div", "", "pi-call-transcript"), caption = el("p", "", "pi-call-caption");
    pane.hidden = true;
    pane.setAttribute("role", "region");
    pane.setAttribute("aria-label", "语音对话");
    status.setAttribute("role", "status");
    body.hidden = true;
    body.setAttribute("role", "log");
    body.setAttribute("aria-label", "通话文字记录");
    for (let i = 0; i < 5; i++) wave.append(el("i"));
    info.append(name, status);
    function button4(label5, glyph, action) {
      const b = el("button", "", "pi-call-control");
      b.type = "button";
      b.title = label5;
      b.setAttribute("aria-label", label5);
      b.append(icon(glyph));
      b.onclick = action;
      return b;
    }
    const setup = button4("语音设置", "SlidersIcon", () => {
      onClose();
      onSetup();
    }), toggle2 = button4("展开通话文字", "TranscriptIcon", () => {
      body.hidden = !body.hidden;
      toggle2.setAttribute("aria-expanded", String(!body.hidden));
      toggle2.setAttribute("aria-label", body.hidden ? "展开通话文字" : "收起通话文字");
      toggle2.title = toggle2.getAttribute("aria-label");
      if (!body.hidden) body.scrollTop = body.scrollHeight;
    }), pause = button4("暂停聆听", "MicIcon", onPause), end = button4("结束语音对话", "CallEndIcon", onClose);
    end.classList.add("pi-call-end");
    toggle2.setAttribute("aria-expanded", "false");
    bar.append(face, wave, info, setup, toggle2, pause, end);
    pane.append(bar, body);
    host.append(pane);
    let markKey = "", turnKey = null;
    return { update(text, active2, details = {}) {
      pane.hidden = !active2;
      if (!active2) {
        markKey = turnKey = null;
        body.replaceChildren();
        body.hidden = true;
        toggle2.setAttribute("aria-expanded", "false");
        toggle2.setAttribute("aria-label", "展开通话文字");
        toggle2.title = "展开通话文字";
        return;
      }
      const target = getTarget(), state = getState(), item = (target?.kind === "room" ? state.rooms : state.bots).find((v) => v.id === target?.id);
      if (!item) return;
      const key = JSON.stringify([target, item.avatar, item.color, item.members]);
      if (markKey !== key) {
        markKey = key;
        face.replaceChildren(target.kind === "room" ? cluster(item, 36, false) : avatar2(item, 36, false, false));
      }
      name.textContent = item.name;
      status.textContent = text;
      pane.dataset.phase = details.phase || "";
      wave.style.setProperty("--level", Math.min(1, Math.max(0, details.level || 0)));
      pause.setAttribute("aria-pressed", String(!!details.paused));
      pause.setAttribute("aria-label", details.paused ? "恢复聆听" : "暂停聆听");
      pause.title = pause.getAttribute("aria-label");
      if (pause.classList.contains("is-muted") !== !!details.paused) {
        pause.classList.toggle("is-muted", !!details.paused);
        pause.replaceChildren(icon(details.paused ? "MicOffIcon" : "MicIcon"));
      }
      const turns = details.transcript || [], nearBottom = body.scrollHeight - body.scrollTop - body.clientHeight < 60;
      if (turns !== turnKey) {
        turnKey = turns;
        body.replaceChildren();
        for (const turn of turns) {
          const row3 = el("div", "", "pi-call-turn pi-call-" + turn.role);
          row3.append(el("small", turn.role === "user" ? "你" : item.name), el("p", turn.text));
          body.append(row3);
        }
        body.append(caption);
      }
      caption.textContent = details.caption || "";
      caption.hidden = !caption.textContent || ["thinking", "speaking"].includes(details.phase);
      if (nearBottom) body.scrollTop = body.scrollHeight;
    }, dispose() {
      pane.remove();
    } };
  }

  // voice-interruption.mjs
  var chars = (text) => Array.from(String(text || "")).map((char, index) => ({ char: char.toLocaleLowerCase(), index })).filter((v) => /[\p{L}\p{N}]/u.test(v.char));
  var norm = (text) => chars(text).map((v) => v.char).join("");
  function withoutSpeechPrefix(text, count) {
    const input3 = String(text || ""), map = chars(input3);
    if (!count) return input3.trim();
    return count >= map.length ? "" : Array.from(input3).slice(map[count].index).join("").trim();
  }
  function meaningfulSpeech(text) {
    const clean = norm(text);
    if (clean === "停") return true;
    return /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}]/u.test(clean) ? clean.length >= 2 : clean.length >= 3;
  }
  function playbackEchoGuard(spoken) {
    const reference = norm(spoken).slice(0, 16e3);
    let skip = 0, locked = false, lastText, lastCandidate, cutText, cutSkip, cutResult;
    const cut = (text) => {
      if (text !== cutText || skip !== cutSkip) {
        cutText = text;
        cutSkip = skip;
        cutResult = withoutSpeechPrefix(text, skip);
      }
      return cutResult;
    };
    return {
      candidate(text) {
        if (locked) return cut(text);
        if (text === lastText) return lastCandidate;
        const input3 = norm(text);
        let at = 0;
        while (at < input3.length) {
          let longest = 0, high = Math.min(reference.length, input3.length - at);
          while (longest < high) {
            const middle = Math.ceil((longest + high) / 2);
            if (reference.includes(input3.slice(at, at + middle))) longest = middle;
            else high = middle - 1;
          }
          if (longest < 3) {
            if (at === 0 && longest === input3.length) {
              at = input3.length;
            }
            break;
          }
          at += longest;
        }
        skip = at;
        lastText = text;
        return lastCandidate = cut(text);
      },
      commit() {
        locked = true;
      },
      result: cut
    };
  }

  // voice.mjs
  var labels = { starting: "正在开启麦克风…", listening: "正在聆听…", transcribing: "正在转写…", thinking: "正在思考…", speaking: "正在朗读…", paused: "已暂停", error: "语音已暂停" };
  var activeStatuses = /* @__PURE__ */ new Set(["queued", "launching", "running", "waiting", "waiting_teammates"]);
  function createVoice({ call, getTarget, getState = () => ({ bots: [], rooms: [], jobs: [] }), insert, send, notice, onStatus, captureAudio = openCapture, makeDetector = turnDetector }) {
    let recording = null, target = null, conversation = false, paused = false, starting = false, working = false, generation = 0, frame, timer, recognition, disposed = false, phase = "", caption = "", waiting = null, pendingReply = null, configuration, captureAbort, captureContext = null, captureEpoch = 0;
    let transcript = [];
    const remember = (role, text) => {
      transcript = [...transcript, { id: crypto.randomUUID(), role, text }].slice(-100);
    };
    const key = (t) => t?.kind + ":" + t?.id;
    const valid = (token) => !disposed && token === generation && key(getTarget()) === key(target);
    let ttsAudio = null, playResolve = null, playback = null, speechEpoch = 0;
    const ttsRequests = /* @__PURE__ */ new Set();
    const speechConfig = () => configuration?.speechGlobal || Object.values(configuration?.speech || {})[0];
    const interruptionMode = () => speechConfig()?.interruption || "speaker";
    function stopSpeech() {
      speechEpoch++;
      playback = null;
      window.speechSynthesis?.cancel();
      const audio = ttsAudio;
      ttsAudio = null;
      if (audio) {
        audio.onended = audio.onerror = null;
        audio.pause();
        audio.removeAttribute("src");
        audio.load();
      }
      playResolve?.(false);
      playResolve = null;
      for (const requestId of ttsRequests) void call("team.extensions", { action: "ttsCancel", requestId }).catch(() => {
      });
      ttsRequests.clear();
    }
    function status(next, text = caption, level = 0) {
      phase = next;
      caption = text;
      const interruptible = next === "speaking" && !!recording && interruptionMode() !== "off";
      onStatus(interruptible ? "正在朗读 · 说话可打断" : labels[next] || "", conversation, { phase: next, caption: text, level, paused, interruptible, microphoneActive: !!recording, transcript });
    }
    function stopCapture() {
      captureEpoch++;
      captureAbort?.abort();
      captureAbort = null;
      cancelAnimationFrame(frame);
      clearTimeout(timer);
      recording?.cancel();
      recording = null;
      captureContext = null;
      const r = recognition;
      recognition = null;
      if (r) {
        r.onend = null;
        r.onresult = null;
        r.onerror = null;
        r.abort();
      }
    }
    function halt() {
      generation++;
      conversation = false;
      paused = false;
      starting = false;
      working = false;
      waiting = null;
      pendingReply = null;
      configuration = null;
      stopCapture();
      stopSpeech();
      target = null;
      status("", "");
    }
    function fail2(error) {
      if (disposed) return;
      stopCapture();
      stopSpeech();
      starting = false;
      working = false;
      const text = { blocked: "麦克风权限被阻止，请检查系统录音权限。", unavailable: "当前环境不能使用麦克风，请检查 DriFox 的录音权限。", failed: "无法开启麦克风，请检查录音设备。" }[error.kind] || error.message || String(error);
      notice(text);
      if (conversation) {
        paused = true;
        status("error", text);
      } else halt();
    }
    function serviceBot() {
      const state = getState();
      if (target.kind === "bot") return target.id;
      const room = state.rooms.find((r) => r.id === target.id);
      const ids = [room?.adminId, ...room?.members || []].filter(Boolean);
      return ids.find((id) => configuration?.speech?.[id]) || ids[0];
    }
    async function transcribe(bytes, botId, token) {
      const encoded = base64Of(bytes), upload = await call("team.speech", { action: "begin", botId });
      try {
        for (let at = 0; at < encoded.length; at += 48e3) {
          if (!valid(token)) throw Error("录音已取消。");
          await call("team.speech", { action: "chunk", botId, id: upload.id, offset: at, chunk: encoded.slice(at, at + 48e3) });
        }
        if (!valid(token)) throw Error("录音已取消。");
        return await call("team.speech", { action: "transcribe", botId, id: upload.id });
      } catch (e) {
        await call("team.speech", { action: "cancel", botId, id: upload.id }).catch(() => {
        });
        throw e;
      }
    }
    function accept(text, token) {
      if (!valid(token) || paused) return;
      working = false;
      text = String(text || "").trim();
      if (!text) {
        if (conversation) void start();
        else status("", "");
        return;
      }
      if (!conversation) {
        insert(text);
        status("", "");
        return;
      }
      const state = getState(), baseline = /* @__PURE__ */ new Set([...state.jobs.map((j) => j.id), ...state.bots.flatMap((b) => b.chat || []).map((l) => l.id), ...state.rooms.flatMap((r) => r.log || []).map((l) => l.id)]);
      remember("user", text);
      const entry = send(text, { ...target });
      waiting = { entry, messageId: entry?.id, baseline, at: Date.now(), seen: false };
      status("thinking", text);
    }
    async function finish() {
      if (!recording || working) return;
      cancelAnimationFrame(frame);
      clearTimeout(timer);
      const capture = recording, context = captureContext;
      recording = null;
      captureContext = null;
      working = true;
      const token = generation, botId = serviceBot();
      const watching = context?.guard && !context.heardUser;
      if (!watching) status("transcribing");
      try {
        const bytes = await capture.finish(60);
        if (!valid(token)) return;
        if (!bytes) {
          working = false;
          if (conversation) void start();
          return;
        }
        const result = typeof bytes.transcript === "string" ? { text: bytes.transcript } : await transcribe(bytes, botId, token);
        let text = result.text;
        if (context?.guard) {
          text = context.heardUser ? context.guard.result(text) : context.guard.candidate(text);
          if (!context.heardUser && (!meaningfulSpeech(text) || performance.now() - context.lastVoice > 1800)) text = "";
        }
        working = false;
        if (!text?.trim()) {
          if (conversation) void start();
          else status("", "");
          return;
        }
        if (playback) stopSpeech();
        accept(text, token);
      } catch (e) {
        if (valid(token)) fail2(e);
      } finally {
        if (valid(token)) working = false;
      }
    }
    async function start() {
      if (disposed || paused || starting || recording || recognition || working || waiting) return;
      if (!target) {
        const selected2 = getTarget();
        if (!selected2) throw Error("请先选择一个 Bot 或群聊。");
        target = { ...selected2 };
      }
      const token = generation, epoch = ++captureEpoch, monitor = playback;
      starting = true;
      if (!playback) status("starting", "");
      try {
        if (!configuration) {
          const value = await call("team.extensions", { action: "get" });
          if (!valid(token)) return;
          configuration = value.config;
        }
        const saved = configuration.speechGlobal || Object.values(configuration.speech || {}).find((c) => c.enabled !== false) || Object.values(configuration.speech || {})[0];
        if (!saved) throw Error("请先在语音设置中保存并使用一个转写服务。");
        const provider = saved.defaultProvider || saved.provider, profile = saved.profiles?.[provider] || saved;
        if (!conversation && profile.enabled === false) throw Error("默认语音服务已停用，请在语音设置中启用并保存。");
        const abort = captureAbort = new AbortController();
        let capture;
        capture = await captureAudio({ botId: serviceBot(), realtime: true, mode: conversation ? "call" : "dictation", signal: abort.signal, onTranscribing: () => {
          if (valid(token) && recording === capture) void finish();
        } });
        if (!valid(token) || paused || epoch !== captureEpoch) {
          capture.cancel();
          return;
        }
        recording = capture;
        const context = captureContext = { guard: monitor ? playbackEchoGuard(interruptionMode() === "headphones" || capture.echoCancellation === true ? "" : monitor.text) : null, heardUser: false, lastVoice: -Infinity, loudSince: null, candidate: "", candidateSince: 0, endedAt: 0 };
        const detector = makeDetector({ quietMs: conversation ? 800 : 1200 });
        status(playback ? "speaking" : "listening", playback?.text || "");
        const tick = () => {
          if (recording !== capture) return;
          try {
            const level = capture.level(), now = performance.now(), partial = capture.partial?.() || "";
            if (level >= 0.07) {
              context.lastVoice = now;
              context.loudSince ??= now;
            } else context.loudSince = null;
            let canFinish = true;
            if (context.guard && !context.heardUser) {
              canFinish = false;
              const candidate = context.guard.candidate(partial), mode = interruptionMode();
              if (!playback && !context.endedAt) context.endedAt = now;
              const fast = (mode === "headphones" || capture.echoCancellation === true) && context.loudSince !== null && now - context.loudSince >= 180;
              if (candidate !== context.candidate) {
                if (!context.candidate || !candidate.startsWith(context.candidate)) context.candidateSince = now;
                context.candidate = candidate;
              }
              const recognized = meaningfulSpeech(candidate) && now - context.lastVoice < 1800 && now - context.candidateSince >= 120;
              if (fast || recognized) {
                context.guard.commit();
                context.heardUser = true;
                stopSpeech();
                detector(1, now);
                canFinish = true;
                status("listening", candidate, level);
              } else if (context.endedAt && now - context.endedAt > 700 && !candidate) {
                context.guard.commit();
              }
            }
            status(playback ? "speaking" : "listening", playback?.text || (context.guard ? context.guard.result(partial) : partial), level);
            if (conversation && canFinish && detector(level, now, context.guard ? context.guard.result(partial) : partial) === "done") {
              void finish();
              return;
            }
            frame = requestAnimationFrame(tick);
          } catch (error) {
            if (valid(token)) fail2(error);
          }
        };
        frame = requestAnimationFrame(tick);
        timer = setTimeout(finish, conversation ? 55e3 : 6e4);
      } catch (e) {
        if (valid(token) && epoch === captureEpoch) fail2(e);
      } finally {
        if (token === generation && epoch === captureEpoch) starting = false;
      }
    }
    function beginPlayback(text, after) {
      stopSpeech();
      const item = playback = { text, after, token: generation, epoch: speechEpoch };
      if (after) {
        status("speaking", text);
        if (interruptionMode() !== "off") void start();
      }
      return item;
    }
    const ownsPlayback = (item) => playback === item && item.epoch === speechEpoch && !disposed && item.token === generation && (!item.after || valid(item.token)) && !paused;
    function playbackEnded(item) {
      if (!ownsPlayback(item)) return;
      playback = null;
      if (conversation && item.after) {
        if (recording) status("listening", "");
        else if (!starting && !working) void start();
      }
    }
    function speak(text, after) {
      const saved = configuration?.speechGlobal || Object.values(configuration?.speech || {})[0];
      if (saved?.tts?.provider === "custom") {
        void cloudSpeak(text, after);
        return;
      }
      const token = generation;
      if (!window.speechSynthesis || !window.SpeechSynthesisUtterance) {
        if (after) fail2(Error("当前环境不支持系统语音朗读。"));
        else notice("当前环境不支持系统朗读。");
        return;
      }
      const clean = String(text).replace(/```[\s\S]*?```/g, "代码已省略").replace(/[#*_`]/g, "").slice(0, 16e3), u = new window.SpeechSynthesisUtterance(clean), item = beginPlayback(clean, after);
      u.lang = /[\u4e00-\u9fff]/.test(text) ? "zh-CN" : "en-US";
      const voice = window.speechSynthesis.getVoices?.().find((v) => v.voiceURI === saved?.tts?.voice);
      if (voice) u.voice = voice;
      u.onend = () => playbackEnded(item);
      u.onerror = (e) => {
        if (ownsPlayback(item) && e.error !== "canceled" && e.error !== "interrupted") fail2(Error("系统朗读失败：" + e.error));
      };
      window.speechSynthesis.speak(u);
    }
    async function cloudSpeak(text, after) {
      const clean = String(text).replace(/```[\s\S]*?```/g, "代码已省略").replace(/[#*_`]/g, "").slice(0, 16e3), item = beginPlayback(clean, after);
      const fetchPart = async (at) => {
        if (!ownsPlayback(item)) return null;
        const requestId = crypto.randomUUID();
        ttsRequests.add(requestId);
        try {
          return await call("team.extensions", { action: "ttsSpeak", requestId, text: clean.slice(at, at + 220) });
        } finally {
          ttsRequests.delete(requestId);
        }
      };
      try {
        let next = fetchPart(0);
        for (let at = 0; at < clean.length; at += 220) {
          const result = await next;
          if (!ownsPlayback(item) || !result) return;
          next = at + 220 < clean.length ? fetchPart(at + 220) : null;
          next?.catch(() => {
          });
          const audio = ttsAudio = new Audio(result.dataUrl);
          const played = await new Promise((resolve2, reject) => {
            playResolve = resolve2;
            audio.onended = () => resolve2(true);
            audio.onerror = () => reject(Error("朗读音频无法播放。"));
            audio.play().catch(reject);
          });
          if (!ownsPlayback(item)) return;
          playResolve = null;
          if (ttsAudio === audio) ttsAudio = null;
          audio.onended = audio.onerror = null;
          audio.removeAttribute("src");
          audio.load();
          if (!played) return;
        }
        playbackEnded(item);
      } catch (e) {
        if (ownsPlayback(item)) fail2(e);
      }
    }
    function update(state) {
      if (!conversation || !waiting) return;
      const w = waiting;
      if (w.entry?.delivery === "failed") {
        waiting = null;
        fail2(Error(w.entry.error || "语音消息发送失败，请在聊天中重试。"));
        return;
      }
      let replies = [], pending = false, error = "";
      if (target.kind === "bot") {
        const bot = state.bots.find((b) => b.id === target.id);
        if (!bot) {
          halt();
          return;
        }
        const jobs = state.jobs.filter((j) => j.botId === target.id && !j.roomId && (w.messageId ? j.clientMessageId === w.messageId : !w.baseline.has(j.id)));
        const lines = (bot.chat || []).filter((l) => !w.baseline.has(l.id));
        w.seen ||= jobs.length > 0 || lines.some((l) => l.clientMessageId === w.messageId);
        pending = bot.planning || jobs.some((j) => activeStatuses.has(j.status));
        replies = [...jobs.filter((j) => j.status === "completed").map((j) => j.result), ...lines.filter((l) => l.who === bot.name && l.coordinator).map((l) => l.text)].filter(Boolean);
        error = jobs.find((j) => ["error", "aborted", "needs_review", "not_started"].includes(j.status))?.error || "";
      } else {
        const room = state.rooms.find((r) => r.id === target.id);
        if (!room) {
          halt();
          return;
        }
        const line = room.log?.find((l) => l.clientMessageId === w.messageId);
        w.seen ||= !!line;
        const jobs = state.jobs.filter((j) => j.roomId === target.id && !w.baseline.has(j.id));
        pending = room.planning || jobs.some((j) => activeStatuses.has(j.status));
        const lines = (room.log || []).filter((l) => !w.baseline.has(l.id) && l.who !== "User" && l.who !== "System" && !l.progress && l.text);
        const summaries = lines.filter((l) => l.summary);
        replies = (summaries.length ? summaries : lines.filter((l) => l.jobId || l.coordinator)).map((l) => l.who + "：" + l.text);
        error = jobs.find((j) => j.status === "error")?.error || "";
      }
      if (!w.seen) {
        if (Date.now() - w.at > 18e4) {
          waiting = null;
          fail2(Error("语音消息未被接收，请检查聊天中的发送状态后重试。"));
        }
        return;
      }
      if (pending) return;
      if (!replies.length && !error) {
        if (Date.now() - w.at > 18e4) {
          waiting = null;
          fail2(Error("尚未收到回复，请检查会话执行状态。"));
        }
        return;
      }
      waiting = null;
      if (error && !replies.length) {
        fail2(Error(error));
        return;
      }
      pendingReply = replies.join("\n\n");
      remember("assistant", pendingReply);
      if (paused) return;
      const reply = pendingReply;
      pendingReply = null;
      speak(reply, true);
    }
    return {
      async toggle() {
        if (conversation) {
          halt();
          return;
        }
        if (working) return;
        if (starting) {
          halt();
          return;
        }
        if (recording) {
          await finish();
          return;
        }
        if (recognition) {
          recognition.stop();
          return;
        }
        await start();
      },
      async continuous() {
        if (conversation) {
          halt();
          return;
        }
        halt();
        const selected2 = getTarget();
        if (!selected2) {
          notice("请先选择一个 Bot 或群聊。");
          return;
        }
        target = { ...selected2 };
        transcript = [];
        conversation = true;
        await start();
      },
      pause() {
        if (!conversation) return;
        paused = !paused;
        generation++;
        stopCapture();
        working = false;
        starting = false;
        stopSpeech();
        if (paused) {
          status("paused");
          return;
        }
        configuration = null;
        if (waiting) {
          status("thinking");
          update(getState());
        } else if (pendingReply) {
          const reply = pendingReply;
          pendingReply = null;
          speak(reply, true);
        } else void start();
      },
      update,
      selectionChanged: halt,
      speak: async (text) => {
        try {
          configuration ??= (await call("team.extensions", { action: "get" })).config;
          speak(text, false);
        } catch (e) {
          notice(e.message || String(e));
        }
      },
      stop: halt,
      dispose() {
        halt();
        disposed = true;
      }
    };
  }

  // dictation-wave.mjs
  function createDictationWave(count = 17) {
    let envelope = 0, last;
    return { reset() {
      envelope = 0;
      last = void 0;
    }, frame(level, now, reduced = false) {
      const dt = last === void 0 ? 16 : Math.min(64, Math.max(0, now - last));
      last = now;
      const target = Math.min(1, Math.max(0, Number(level) || 0));
      envelope += (target - envelope) * (1 - Math.exp(-dt / (target > envelope ? 65 : 180)));
      return Array.from({ length: count }, (_, i) => {
        const position = (i - (count - 1) / 2) / (count / 2), weight = 0.45 + 0.55 * (1 - position * position);
        const carrier = reduced ? 0.7 : 0.38 + 0.42 * (0.5 + 0.5 * Math.sin(now / 190 + i * 0.72)) + 0.2 * (0.5 + 0.5 * Math.sin(now / 310 - i * 0.43));
        return (3 + envelope * 24 * weight * carrier) / 28;
      });
    } };
  }

  // dictation-view.mjs
  function createDictationView({ host, button: button4, onStop, onCancel, enabled = () => true }) {
    const pill = el("div", "", "pi-dictation");
    pill.hidden = true;
    pill.setAttribute("aria-label", "语音输入状态");
    const wave = el("div", "", "pi-dictation-wave");
    wave.setAttribute("aria-hidden", "true");
    const bars = Array.from({ length: 17 }, () => {
      const bar = el("i");
      wave.append(bar);
      return bar;
    });
    const label5 = el("span", "", "pi-dictation-label");
    label5.setAttribute("role", "status");
    const duration = el("span", "", "pi-dictation-duration"), hint = el("kbd", "Alt V");
    const stop = el("button", "", "pi-dictation-stop");
    stop.type = "button";
    stop.title = "停止并转写";
    stop.setAttribute("aria-label", "停止录音并转写");
    stop.append(el("i"));
    const cancel = el("button", "", "pi-dictation-cancel");
    cancel.type = "button";
    cancel.title = "取消（Esc）";
    cancel.setAttribute("aria-label", "取消语音输入");
    cancel.append(icon("CloseIcon"));
    pill.append(wave, label5, duration, hint, stop, cancel);
    host.append(pill);
    let phase = "", since = 0, seconds = -1;
    const waveform = createDictationWave(bars.length), motion = matchMedia("(prefers-reduced-motion: reduce)");
    stop.onclick = onStop;
    cancel.onclick = onCancel;
    const shortcut = "语音输入（Alt+V；备用 Ctrl+Shift+Space）";
    button4.title = shortcut;
    button4.setAttribute("aria-keyshortcuts", "Alt+V Control+Shift+Space");
    const keydown = (event) => {
      if (!enabled() || event.repeat || event.isComposing || event.keyCode === 229) return;
      const tree = host.getRootNode();
      if (tree.host?.closest("[inert],[hidden]") || tree.querySelector("dialog[open]")) return;
      const primary = (event.code === "KeyV" || event.key?.toLowerCase() === "v") && event.altKey && !event.ctrlKey && !event.shiftKey && !event.metaKey;
      const legacy = (event.code === "Space" || event.key === " ") && event.ctrlKey && event.shiftKey && !event.altKey && !event.metaKey;
      const escape = event.key === "Escape" && !!phase;
      if (!primary && !legacy && !escape) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      if (escape) onCancel();
      else void Promise.resolve(onStop()).catch(() => {
      });
    };
    window.addEventListener("keydown", keydown, true);
    return { update(text, continuous, details = {}) {
      const next = continuous ? "" : details.phase || "";
      if (next !== phase) {
        if (next === "listening") {
          since = performance.now();
          seconds = -1;
          waveform.reset();
        }
        phase = next;
        pill.dataset.phase = next;
        pill.hidden = !["starting", "listening", "transcribing"].includes(next);
        button4.setAttribute("aria-pressed", String(!pill.hidden));
        button4.dataset.voicePhase = next;
        button4.title = next === "listening" ? "停止并转写（Alt+V）" : next === "transcribing" ? "正在转写…" : next === "starting" ? "正在开启麦克风…" : shortcut;
        button4.setAttribute("aria-label", button4.title);
        label5.textContent = { starting: "正在开启麦克风", listening: "正在录音", transcribing: "正在转写" }[next] || "";
        stop.hidden = next !== "listening";
        duration.hidden = next !== "listening";
        hint.hidden = next === "transcribing";
      }
      if (next === "listening") {
        const now = performance.now(), elapsed = Math.floor((now - since) / 1e3);
        if (elapsed !== seconds) {
          seconds = elapsed;
          duration.textContent = Math.floor(elapsed / 60) + ":" + String(elapsed % 60).padStart(2, "0");
        }
        waveform.frame(details.level, now, motion.matches).forEach((scale, i) => {
          bars[i].style.transform = `scaleY(${scale.toFixed(4)})`;
        });
      }
    }, dispose() {
      window.removeEventListener("keydown", keydown, true);
      pill.remove();
    } };
  }

  // microphone-settings.mjs
  function createMicrophoneSettings({ host, call, notice }) {
    const dialog = el("dialog", "", "pi-mic-dialog"), head = el("header"), title = el("h2", "麦克风"), close = el("button", "", "bt-round");
    close.type = "button";
    close.setAttribute("aria-label", "关闭麦克风设置");
    close.append(icon("CloseIcon"));
    head.append(title, close);
    const label5 = el("label", "输入设备"), select2 = el("select");
    select2.setAttribute("aria-label", "输入设备");
    label5.append(select2);
    const actions = el("div", "", "pi-mic-actions"), detect = el("button", "刷新设备"), test = el("button", "测试麦克风"), meter = el("div", "", "pi-mic-meter"), fill = el("i"), status = el("p", "设备选择仅保存在本机。测试音频不会上传。");
    status.setAttribute("role", "status");
    meter.append(fill);
    actions.append(detect, test);
    dialog.append(head, label5, actions, meter, status, el("p", "录音只在你主动开启时采集。快捷键 Alt+V 开始 / 停止；备用 Ctrl+Shift+Space；Esc 取消。", "feature-note"));
    host.append(dialog);
    let id = "", timer, disposed = false, testing = false;
    async function cancel() {
      const active2 = id;
      id = "";
      clearTimeout(timer);
      fill.style.width = "0";
      test.textContent = "测试麦克风";
      select2.disabled = false;
      if (active2) await call("team.microphone", { action: "cancel", id: active2 }).catch(() => {
      });
    }
    async function refresh() {
      detect.disabled = true;
      try {
        const value = await call("team.microphone", { action: "devices" });
        const prior = localStorage.getItem("pi-bot.microphone-native") || "";
        select2.replaceChildren(new Option("系统默认麦克风", ""));
        value.devices.forEach((d) => select2.append(new Option(d.label, d.deviceId)));
        if (prior && !value.devices.some((d) => d.deviceId === prior)) select2.append(new Option("上次选择的设备（已断开，请重新选择）", prior));
        select2.value = prior;
        status.textContent = "检测到 " + value.devices.length + " 个输入设备。测试音频不会上传。";
      } catch (error) {
        status.textContent = error.message;
      } finally {
        detect.disabled = false;
      }
    }
    async function poll() {
      if (!id || disposed) return;
      try {
        const result = await call("team.microphone", { action: "read", id });
        if (result.error) throw Error(result.error);
        fill.style.width = Math.round((result.level || 0) * 100) + "%";
        if (["done", "cancelled"].includes(result.status)) {
          await cancel();
          status.textContent = "测试已结束。";
          return;
        }
        timer = setTimeout(poll, 100);
      } catch (error) {
        status.textContent = error.message;
        await cancel();
      }
    }
    select2.onchange = () => localStorage.setItem("pi-bot.microphone-native", select2.value);
    detect.onclick = refresh;
    test.onclick = async () => {
      if (testing) return;
      if (id) {
        await cancel();
        status.textContent = "测试已停止。";
        return;
      }
      testing = true;
      test.disabled = true;
      select2.disabled = true;
      try {
        status.textContent = "正在开启麦克风…";
        const result = await call("team.microphone", { action: "test", deviceId: select2.value });
        if (disposed || !dialog.open) {
          await call("team.microphone", { action: "cancel", id: result.id });
          return;
        }
        id = result.id;
        test.textContent = "停止测试";
        status.textContent = "请说话，观察音量条。测试会在 15 秒后自动停止。";
        void poll();
      } catch (error) {
        status.textContent = error.message;
      } finally {
        testing = false;
        test.disabled = false;
        select2.disabled = !!id;
      }
    };
    close.onclick = () => dialog.close();
    dialog.addEventListener("close", () => void cancel());
    dialog.addEventListener("click", (event) => {
      if (event.target === dialog) {
        const r = dialog.getBoundingClientRect();
        if (event.clientX < r.left || event.clientX > r.right || event.clientY < r.top || event.clientY > r.bottom) dialog.close();
      }
    });
    return { async open() {
      try {
        const value = await call("team.microphone", { action: "setup" });
        if (!value.native) return;
        if (disposed) return;
        dialog.showModal();
        await refresh();
      } catch (error) {
        notice(error.message);
      }
    }, close() {
      dialog.close();
    }, dispose() {
      disposed = true;
      dialog.close();
      void cancel();
      dialog.remove();
    } };
  }

  // upstream/inks.mjs
  var INKS = {
    deepseek: ["#4D6BFE", "#6A84FF"],
    charcoal: ["#141416", "#F1F2F4"],
    graphite: ["#2D2D2D", "#D6D6DA"],
    rose: ["#EC2F6B", "#FF5A7A"],
    sky: ["#0AA8D6", "#2EE6E0"],
    tangerine: ["#FF6900", "#FF8A2E"],
    cobalt: ["#082DFF", "#5C78FF"],
    black: ["#000000", "#FFFFFF"],
    brown: ["#A27952", "#855C36"],
    red: ["#FF3E51", "#E02135"],
    orange: ["#FF781C", "#FF6700"],
    yellow: ["#FFAF38", "#FF9800"],
    green: ["#00C972", "#009957"],
    cyan: ["#1CC3B0", "#00A592"],
    blue: ["#2A92FE", "#0E74E0"],
    violet: ["#A97EFE", "#804EE0"],
    magenta: ["#FF5EB1", "#E02A88"],
    gray: ["#959595", "#777777"],
    aurora: ["#00B8D4", "#2EE6E0"]
  };
  var GRADIENTS = { aurora: [[0, "#A4FFB0"], [0.42, "#00F0E4"], [1, "#2E9EF7"]] };
  var ACCENT_INKS = ["deepseek", "charcoal", "graphite", "rose", "sky", "tangerine", "cobalt"];
  var LEGACY_INKS = { kimi: "charcoal", zai: "graphite", minimax: "rose", stepfun: "sky", mimo: "tangerine", qwen: "cobalt" };
  var isHex = (color) => typeof color === "string" && /^#[0-9a-f]{6}$/i.test(color);
  var luminance = (hex) => [1, 3, 5].map((index) => parseInt(hex.slice(index, index + 2), 16) / 255).map((channel) => channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4).reduce((sum, channel, index) => sum + channel * [0.2126, 0.7152, 0.0722][index], 0);
  var inkName = (color) => INKS[color] ? color : INKS[LEGACY_INKS[color]] ? LEGACY_INKS[color] : "gray";
  var inkFill = (color) => isHex(color) ? color : `var(--bt-ink-${inkName(color)})`;
  var inkText = (color) => color === "black" ? "var(--bt-ink-gray)" : inkFill(color);
  var paintCss = (color) => GRADIENTS[color] ? `linear-gradient(135deg,${GRADIENTS[color].map(([offset, value]) => `${value} ${offset * 100}%`).join(",")})` : inkFill(color);

  // 旧存档的矢量头像别名仍指向同编号的本地图片。
  var LEGACY_SHAPE_ALIASES = Object.freeze({
    whale: "pi-ray",
    star: "pi-spark",
    moon: "pi-comet",
    gumdrop: "pi-droplet",
    peanut: "pi-otter",
    bunny: "pi-sprout",
    kitty: "pi-fox",
    wave: "pi-orbit",
    zed: "pi-comet",
    hex: "pi-mountain",
    saucer: "pi-sailboat",
    beacon: "pi-lantern",
    squircle: "pi-cassette",
    plus: "pi-satellite",
    magnet: "pi-headphones",
    acorn: "pi-mushroom",
    pebbles: "pi-turtle",
    cushion: "pi-backpack",
    ring: "pi-compass",
    gem: "pi-lantern"
  });

  // pi-raster-avatars.mjs
  var artwork = [
    ["pi-cloud", "蓝晶"],
    ["pi-spark", "橙乐"],
    ["pi-sprout", "紫棱"],
    ["pi-leaf", "星莓"],
    ["pi-bloom", "曜石"],
    ["pi-mushroom", "青苔"],
    ["pi-droplet", "新芽"],
    ["pi-comet", "心动"],
    ["pi-orbit", "云泡"],
    ["pi-mountain", "金豆"],
    ["pi-otter", "蓝焰"],
    ["pi-owl", "奶星"],
    ["pi-fox", "紫电"],
    ["pi-seal", "哨兵"],
    ["pi-penguin", "玫晶"],
    ["pi-turtle", "荧光"],
    ["pi-koala", "冰露"],
    ["pi-crab", "可可"],
    ["pi-ray", "光环"],
    ["pi-snail", "墨方"],
    ["pi-rocket", "星芋"],
    ["pi-lantern", "赤铁"],
    ["pi-camera", "数码"],
    ["pi-book", "蜜桃"],
    ["pi-teacup", "蓝翼"],
    ["pi-compass", "花火"],
    ["pi-satellite", "晚安"],
    ["pi-sailboat", "金兔"],
    ["pi-flask", "白团"],
    ["pi-bell", "彩虹"],
    ["pi-cassette", "海戟"],
    ["pi-hourglass", "栗宝"],
    ["pi-puzzle", "银梭"],
    ["pi-headphones", "绒紫"],
    ["pi-backpack", "双子"]
  ];
  const BOT_SHAPE = Object.freeze({
    label: "Bot",
    size: 100,
    path: "M46 20v-5a6 6 0 1 1 8 0v5h12q22 0 22 22v4h3q5 0 5 5v9q0 5-5 5h-3q-1 23-24 23H36Q13 88 12 65H9q-5 0-5-5v-9q0-5 5-5h3v-4q0-22 22-22z",
    layers: [
      '<path d="M34 32h32q12 0 12 12v14q0 12-12 12H34Q22 70 22 58V44q0-12 12-12Z" fill="#ecf3ff" fill-opacity="1"/>',
      '<path d="M39 76h22v3H39zM42 78h3v7h-3zM55 78h3v7h-3z" fill="#ecf3ff" fill-opacity="1"/>',
      '<path d="M85 34q3 5 3 14v17q-1 23-24 23H36q-13 0-19-10 8 5 21 5h25q20 0 20-20V45z" fill="#000" fill-opacity=".14"/>',
      '<path d="M26 28q4-4 13-4h22q5 0 8 2H39q-10 0-13 9l-5 11v-7q0-7 5-11Z" fill="#fff" fill-opacity=".16"/>'
    ].join(""),
    eyes: [[38, 51, 9, 17, 0], [62, 51, 9, 17, 0]]
  });
  /** @type {Record<string, {label: string, size: number, raster?: string}>} */
  const SHAPES = { "pi-bot": BOT_SHAPE };
  artwork.forEach(([id, name], index) => {
    const number = String(index + 1).padStart(2, "0");
    SHAPES[id] = { label: `${number} · ${name}`, raster: `assets/avatars/${number}.png`, size: 256 };
  });
  for (let index = 1; index <= 79; index++) {
    const number = String(index).padStart(3, "0");
    const raster = `assets/avatars/custom-${number}.webp`;
    SHAPES[`pi-custom-${number}`] = { label: `Bot 头像 ${index}`, raster, size: 256 };
  }
  const PICKER_SHAPES = Object.keys(SHAPES);
  var PICKER_COLUMNS = 6;
  var DEFAULT_SHAPES = ["pi-cloud", "pi-sprout", "pi-otter", "pi-fox", "pi-owl", "pi-seal", "pi-penguin"];
  var FALLBACK_SHAPE = "pi-cloud";
  var MAIN_LOOK = Object.freeze({ shape: "pi-bot", color: "deepseek" });
  var CHARACTER_COLORS = ["deepseek", "black", "brown", "red", "orange", "yellow", "green", "cyan", "blue", "violet", "magenta", "gray", "aurora"];
  var DEFAULT_COLORS = CHARACTER_COLORS.filter((color) => !["deepseek", "black", "gray", "brown"].includes(color) && !GRADIENTS[color]);
  var isColor = (color) => isHex(color) || Object.hasOwn(INKS, color);
  function fnv1a(text) {
    let value = 2166136261;
    for (let index = 0; index < text.length; index += 1) value = Math.imul(value ^ text.charCodeAt(index), 16777619);
    return value >>> 0;
  }
  function defaultColor(id) {
    const t = fnv1a(id) + 1831565813 | 0;
    let n = Math.imul(t ^ t >>> 15, 1 | t);
    n = n + Math.imul(n ^ n >>> 7, 61 | n) ^ n;
    return DEFAULT_COLORS[Math.floor(((n ^ n >>> 14) >>> 0) / 4294967296 * DEFAULT_COLORS.length)];
  }
  function defaultShape(id) {
    let value = fnv1a(id) | 0;
    value = Math.imul(value ^ value >>> 16, 73244475);
    value = Math.imul(value ^ value >>> 13, 3266489909);
    return DEFAULT_SHAPES[((value ^ value >>> 16) >>> 0) % DEFAULT_SHAPES.length];
  }
  var colorOf = (bot) => isColor(bot?.color) ? bot.color : bot?.id ? defaultColor(String(bot.id)) : "black";
  function lookOf(bot) {
    const avatar2 = bot?.avatar ?? {};
    return {
      shape: hasShape(avatar2.shape) ? shapeId(avatar2.shape) : bot?.id ? defaultShape(String(bot.id)) : FALLBACK_SHAPE,
      image: avatar2.image,
      framing: avatar2,
      color: colorOf(bot)
    };
  }
  var canonicalShape = (id) => typeof id === "string" && Object.hasOwn(LEGACY_SHAPE_ALIASES, id) ? LEGACY_SHAPE_ALIASES[id] : id;
  var hasShape = (id) => typeof id === "string" && Object.hasOwn(SHAPES, canonicalShape(id));
  var shapeId = (id) => hasShape(id) ? canonicalShape(id) : FALLBACK_SHAPE;
  var shapeOf = (id) => SHAPES[shapeId(id)];
  function bodyOf(def, paint, flat = false) {
    return `<g fill-rule="evenodd"><path d="${def.path}" fill="${paint}"/>${flat ? "" : def.layers}</g>`;
  }
  /** @type {(eye: number[]) => string} */
  const eyeMarkup = ([cx, cy, w, h, tilt]) => `<g transform="translate(${cx} ${cy}) rotate(${tilt})"><rect class="bt-eye" x="${-w / 2}" y="${-h / 2}" width="${w}" height="${h}" rx="${w / 2}"/></g>`;
  /** @type {(eye: number[]) => string} */
  const happyEyeMarkup = ([cx, cy, w, h, tilt]) => `<g transform="translate(${cx} ${cy}) rotate(${tilt})"><path class="bt-eye-happy" opacity="0" d="M${-w * 0.62} ${h * 0.14}Q0 ${-h * 0.42} ${w * 0.62} ${h * 0.14}" fill="none" stroke="#000" stroke-width="${w * 0.5}" stroke-linecap="round"/></g>`;
  var maskBox = (size) => `maskUnits="userSpaceOnUse" x="${-size}" y="${-size}" width="${size * 3}" height="${size * 3}"`;
  var holes = (def, eyes) => `<rect x="${-def.size}" y="${-def.size}" width="${def.size * 3}" height="${def.size * 3}" fill="#fff"/>${eyes}`;
  var MASK_ID = "%MASK%";
  var markSerial = 0;
  var nextMarkSerial = () => markSerial += 1;
  var markupCache = /* @__PURE__ */ new Map();
  function characterMarkup(color) {
    // 只有默认 Bot 需要动态着色的矢量图，位图已在 mark 中直接显示。
    const def = BOT_SHAPE;
    if (!markupCache.has(color)) {
      const eyes = `<g class="bt-gaze"><g class="bt-eyes" fill="#223354">${def.eyes.map(eyeMarkup).join("")}${def.eyes.map(happyEyeMarkup).join("")}</g></g>`;
      const stops = GRADIENTS[color];
      const gradient = stops ? `<linearGradient id="${MASK_ID}g" gradientUnits="userSpaceOnUse" x1="18" y1="10" x2="78" y2="92">${stops.map(([offset, value]) => `<stop offset="${offset}" stop-color="${value}"/>`).join("")}</linearGradient>` : "";
      const paint = stops ? `url(#${MASK_ID}g)` : inkFill(color);
      markupCache.set(color, `<defs>${gradient}</defs><g class="bt-b">${bodyOf(def, paint)}${eyes}</g>`);
    }
    return markupCache.get(color);
  }

  // upstream/cluster.mjs
  function clusterSeats(count, frame) {
    if (count === 1) return [[0, 0, frame]];
    if (count === 2) return [[0, 0, frame / 2], [frame / 2, frame / 2, frame / 2]];
    if (count === 3) {
      const size = frame / 2;
      const rest = frame - size;
      return [[rest / 2, 0, size], [0, rest, size], [rest, rest, size]];
    }
    const half = frame / 2;
    return [[0, 0, half], [half, 0, half], [0, half, half], [half, half, half]];
  }

  // avatar-framing.mjs
  var clamp = (value, min, max, fallback) => Number.isFinite(value) ? Math.max(min, Math.min(max, value)) : fallback;
  function framing(avatar2 = {}) {
    return { zoom: clamp(avatar2.zoom, 1, 4, 1), focusX: clamp(avatar2.focusX, 0, 1, 0.5), focusY: clamp(avatar2.focusY, 0, 1, 0.5), crop: ["circle", "rounded", "square"].includes(avatar2.crop) ? avatar2.crop : "circle" };
  }
  function frameRect(width, height, avatar2 = {}) {
    const f = framing(avatar2), side = Math.min(width, height) / f.zoom;
    return { x: (width - side) * f.focusX, y: (height - side) * f.focusY, side };
  }
  function paintFrame(container, image, avatar2 = {}) {
    const f = framing(avatar2);
    container.dataset.crop = f.crop;
    const layout = () => {
      if (!image.naturalWidth) return;
      const rect = frameRect(image.naturalWidth, image.naturalHeight, f);
      Object.assign(image.style, { width: image.naturalWidth / rect.side * 100 + "%", height: image.naturalHeight / rect.side * 100 + "%", left: -rect.x / rect.side * 100 + "%", top: -rect.y / rect.side * 100 + "%" });
    };
    image.onload = layout;
    layout();
  }
  async function wholeAvatarImage(file) {
    if (!/^image\/(png|jpeg|webp|gif)$/.test(file.type)) throw Error("请选择 PNG、JPEG、WebP 或 GIF 图片");
    if (file.size > 25 * 1024 * 1024) throw Error("请选择小于 25 MB 的图片");
    const bitmap = await createImageBitmap(file);
    try {
      for (const edge of [640, 480, 320, 240, 160, 96, 64]) {
        const scale = Math.min(1, edge / Math.max(bitmap.width, bitmap.height)), canvas = document.createElement("canvas");
        canvas.width = Math.max(1, Math.round(bitmap.width * scale));
        canvas.height = Math.max(1, Math.round(bitmap.height * scale));
        const ctx = canvas.getContext("2d");
        ctx.imageSmoothingQuality = "high";
        ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
        for (const quality of [0.88, 0.72, 0.55, 0.4]) {
          const url = canvas.toDataURL("image/webp", quality);
          if (url.startsWith("data:image/webp") && url.length < 36e3) return url;
        }
        const png = canvas.toDataURL("image/png");
        if (png.length < 36e3) return png;
      }
      throw Error("这张图片太大，换一张试试");
    } finally {
      bitmap.close?.();
    }
  }
  async function framedAvatarImage(avatar2) {
    const bitmap = await createImageBitmap(await (await fetch(avatar2.image)).blob());
    try {
      const rect = frameRect(bitmap.width, bitmap.height, avatar2), canvas = document.createElement("canvas");
      canvas.width = canvas.height = 160;
      canvas.getContext("2d").drawImage(bitmap, rect.x, rect.y, rect.side, rect.side, 0, 0, 160, 160);
      return canvas.toDataURL("image/webp", 0.85);
    } finally {
      bitmap.close?.();
    }
  }

  // avatar-editor.mjs
  async function avatarImage(file) {
    if (!/^image\/(png|jpeg|webp|gif)$/.test(file.type)) throw new Error("请选择 PNG、JPEG、WebP 或 GIF 图片");
    if (file.size > 25 * 1024 * 1024) throw new Error("请选择小于 25 MB 的图片");
    const bitmap = await createImageBitmap(file);
    const side = 160, canvas = document.createElement("canvas");
    canvas.width = side;
    canvas.height = side;
    const context = canvas.getContext("2d");
    context.imageSmoothingQuality = "high";
    const crop = Math.min(bitmap.width, bitmap.height);
    context.drawImage(bitmap, (bitmap.width - crop) / 2, (bitmap.height - crop) / 2, crop, crop, 0, 0, side, side);
    bitmap.close?.();
    for (const size of [160, 128, 96, 64]) {
      const scaled = document.createElement("canvas");
      scaled.width = scaled.height = size;
      scaled.getContext("2d").drawImage(canvas, 0, 0, size, size);
      for (const quality of [0.9, 0.75, 0.6, 0.45]) {
        const url = scaled.toDataURL("image/webp", quality);
        if (url.startsWith("data:image/webp") && url.length < 36e3) return url;
      }
      const png = scaled.toDataURL("image/png");
      if (png.length < 36e3) return png;
    }
    throw new Error("这张图片太大，换一张试试");
  }
  async function libraryImage(image) {
    const bitmap = await createImageBitmap(await (await fetch(image)).blob());
    try {
      const render = (size, quality) => {
        const canvas = document.createElement("canvas");
        canvas.width = canvas.height = size;
        canvas.getContext("2d").drawImage(bitmap, 0, 0, size, size);
        return canvas.toDataURL("image/webp", quality);
      };
      let full = "";
      for (const size of [160, 128, 96]) {
        for (const quality of [0.75, 0.6, 0.48]) {
          const value = render(size, quality);
          if (value.startsWith("data:image/webp") && value.length <= 36e3) {
            full = value;
            break;
          }
        }
        if (full) break;
      }
      if (!full) throw new Error("这张图片无法压缩到共享头像库的大小，请换一张图片。");
      let thumbnail = "";
      for (const size of [64, 48, 32]) {
        for (const quality of [0.65, 0.5, 0.38]) {
          const value = render(size, quality);
          if (value.startsWith("data:image/webp") && value.length <= 3e3) {
            thumbnail = value;
            break;
          }
        }
        if (thumbnail) break;
      }
      if (!thumbnail) throw new Error("无法生成头像预览，请换一张图片。");
      return { image: full, thumbnail };
    } finally {
      bitmap.close?.();
    }
  }
  function shapeRing(shape, size) {
    const def = shapeOf(shape), unit = def.size / size, id = "pi-ring-" + nextMarkSerial();
    const markup2 = def.raster ? '<rect x="-8" y="-8" width="' + (def.size + 16) + '" height="' + (def.size + 16) + '" rx="48" fill="none" stroke="currentColor" stroke-width="' + unit + '"/>' : '<defs><mask id="' + id + '" ' + maskBox(def.size) + ">" + holes(def, '<g stroke="#000" stroke-width="' + 6 * unit + '" stroke-linejoin="round">' + bodyOf(def, "#000", true) + "</g>") + '</mask></defs><g mask="url(#' + id + ')" stroke="currentColor" stroke-width="' + 8 * unit + '" stroke-linejoin="round">' + bodyOf(def, "currentColor", true) + "</g>";
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("class", "bt-ring");
    svg.setAttribute("viewBox", "0 0 " + def.size + " " + def.size);
    svg.setAttribute("aria-hidden", "true");
    svg.innerHTML = markup2;
    return svg;
  }
  function mark(look, size, live = true, { id = "", gaze = false, pokeable = false } = {}) {
    const span = el("span", "", "bt-mark");
    span.style.cssText = "width:" + size + "px;height:" + size + "px";
    span.style.setProperty("--bt-size", size + "px");
    if (live) {
      span.dataset.live = "";
      span.dataset.fidget = ["hop", "sway", "stretch", "look"][fnv1a(id + ":fidget") % 4];
      span.style.setProperty("--bt-delay", -(fnv1a(id) % 5e3) / 1e3 + "s");
      span.style.setProperty("--bt-fidget-delay", -(fnv1a(id + ":when") % 9e3) / 1e3 + "s");
    }
    if (id && live) span.dataset.botId = id;
    if (gaze) span.dataset.gaze = "";
    span.dataset.state = "idle";
    span.dataset.shape = look.image ? "image" : look.shape;
    if (pokeable) {
      span.dataset.poke = "";
      let timer;
      span.addEventListener("click", () => {
        clearTimeout(timer);
        if (matchMedia("(prefers-reduced-motion: reduce)").matches || span.closest("[data-bt-motion=quiet]")) return;
        span.classList.remove("bt-mark-poke");
        void span.offsetWidth;
        span.classList.add("bt-mark-poke");
        timer = setTimeout(() => span.classList.remove("bt-mark-poke"), 650);
      });
      span.addEventListener("animationend", (event) => {
        if (/^bt-poke/.test(event.animationName)) {
          clearTimeout(timer);
          span.classList.remove("bt-mark-poke");
        }
      });
    }
    if (look.image) {
      const frame = el("span", "", "pi-avatar-photo"), img = document.createElement("img");
      img.className = "bt-mark-img";
      img.src = look.image;
      img.alt = "";
      img.draggable = false;
      frame.append(img);
      paintFrame(frame, img, look.framing);
      span.append(frame);
      return span;
    }
    const shape = shapeOf(look.shape);
    if (shape.raster) {
      // Servo can display a bitmap directly without serializing an SVG on every restyle.
      const image = document.createElement("img");
      image.className = "bt-b bt-raster";
      image.alt = "";
      image.draggable = false;
      image.src = shape.raster;
      span.append(image);
      return span;
    }
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    const box2 = shape.size;
    svg.setAttribute("viewBox", "0 0 " + box2 + " " + box2);
    svg.innerHTML = characterMarkup(look.color).replaceAll(MASK_ID, "pi-mark-" + nextMarkSerial());
    span.append(svg);
    return span;
  }
  function avatarEditor({ bot, onSave, onLibrary = async () => {
    throw Error("暂时无法打开共享头像库，请关闭后重试。");
  }, onError, onClose, anchor }) {
    const box2 = el("div", "", "bt-avedit");
    box2.setAttribute("role", "dialog");
    box2.setAttribute("aria-label", "头像编辑");
    let tab = bot.avatar?.libraryId ? "library" : lookOf(bot).image ? "upload" : "bot", over = false, page = 0, libraryPage = 0, libraryData = null, libraryLoading = false, uploaded = null;
    let disposed = false, uploadEpoch = 0;
    const pageSize = 36;
    const shapeButtons = /* @__PURE__ */ new Map(), colorButtons = /* @__PURE__ */ new Map();
    function choose2(patch) {
      if (disposed) return;
      bot = { ...bot, ...patch };
      const look = lookOf(bot);
      for (const [id, button4] of shapeButtons) {
        button4.setAttribute("aria-pressed", String(!look.image && look.shape === id));
        const prior = button4.querySelector(".bt-mark");
        if (!shapeOf(id).raster && prior?.dataset.color !== look.color) {
          const next = mark({ shape: id, color: look.color }, 36);
          next.dataset.color = look.color;
          next.removeAttribute("data-live");
          prior?.replaceWith(next);
        }
      }
      for (const [color, button4] of colorButtons) button4.setAttribute("aria-pressed", String(look.color === color));
      syncPalette(look);
      try {
        Promise.resolve(onSave(patch)).catch(fail2);
      } catch (error) {
        fail2(error);
      }
    }
    const top = el("div", "", "bt-avedit-top");
    const tabs = el("div", "", "bt-avedit-tabs");
    tabs.setAttribute("role", "tablist");
    tabs.setAttribute("aria-label", "头像来源");
    tabs.append(el("span", "", "bt-thumb"));
    const tabButtons = {};
    for (const [id, label5] of [["bot", "图标"], ["upload", "上传"], ["library", "共享库"]]) {
      const button4 = el("button", label5, "bt-avedit-tab");
      button4.type = "button";
      button4.setAttribute("role", "tab");
      button4.onclick = () => {
        tab = id;
        if (id === "library") void loadLibrary(libraryPage);
        else draw();
      };
      tabButtons[id] = button4;
      tabs.append(button4);
    }
    const reset = el("button", "重置", "bt-avedit-tab bt-avedit-reset");
    reset.type = "button";
    reset.title = "恢复默认形象";
    reset.onclick = () => {
      choose2({ avatar: null, color: null });
      tab = "bot";
      draw();
    };
    top.append(tabs, reset);
    const body = el("div");
    let palette2, artworkNote;
    function syncPalette(look) {
      const fixed = Boolean(shapeOf(look.shape).raster);
      if (palette2) palette2.hidden = fixed;
      if (artworkNote) artworkNote.hidden = !fixed;
    }
    box2.append(top, body);
    const file = document.createElement("input");
    file.type = "file";
    file.accept = "image/png,image/jpeg,image/webp,image/gif";
    file.hidden = true;
    file.onchange = () => {
      const chosen = file.files?.[0];
      file.value = "";
      if (chosen) upload(chosen);
    };
    box2.append(file);
    function fail2(error) {
      onError(error?.message || String(error));
    }
    async function upload(chosen) {
      if (!chosen) return;
      const epoch = ++uploadEpoch;
      box2.setAttribute("aria-busy", "true");
      try {
        const image = await wholeAvatarImage(chosen);
        if (disposed || epoch !== uploadEpoch) return;
        uploaded = { image, name: String(chosen.name || "").replace(/\.[^.]+$/, "").slice(0, 80) };
        choose2({ avatar: { image, crop: "circle", zoom: 1, focusX: 0.5, focusY: 0.5 } });
        tab = "upload";
        draw();
      } catch (error) {
        if (!disposed && epoch === uploadEpoch) fail2(error);
      } finally {
        if (!disposed && epoch === uploadEpoch) box2.removeAttribute("aria-busy");
      }
    }
    function framingEditor() {
      const wrap = el("div", "", "pi-avatar-framing"), preview = mark(lookOf(bot), 168, false), image = preview.querySelector("img"), frame = preview.querySelector(".pi-avatar-photo");
      preview.classList.add("pi-avatar-frame");
      preview.setAttribute("aria-label", "头像位置预览");
      preview.title = "拖动图片调整位置，滚轮缩放";
      wrap.append(preview);
      const controls = [];
      const update = (patch) => {
        choose2({ avatar: { ...bot.avatar, ...patch } });
        paintFrame(frame, image, bot.avatar);
        sync();
      };
      function slider(label5, key, min, max, step, format) {
        const row3 = el("label", "", "pi-avatar-range"), head = el("span", "", "pi-avatar-range-label"), value = el("output"), input3 = el("input");
        input3.type = "range";
        input3.min = min;
        input3.max = max;
        input3.step = step;
        input3.setAttribute("aria-label", label5);
        head.append(el("span", label5), value);
        row3.append(head, input3);
        wrap.append(row3);
        input3.oninput = () => update({ [key]: Number(input3.value) });
        controls.push({ input: input3, value, key, format });
      }
      slider("缩放", "zoom", 1, 4, 0.01, (value) => Math.round(value * 100) + "%");
      slider("上下位置", "focusY", 0, 1, 0.01, (value) => Math.round(value * 100) + "%");
      const hint = el("div", "", "pi-avatar-framing-hint"), reset2 = el("button", "重置位置", "bt-more");
      reset2.type = "button";
      reset2.onclick = () => update({ zoom: 1, focusX: 0.5, focusY: 0.5 });
      hint.append(el("span", "拖动调整位置，滚轮缩放"), reset2);
      wrap.append(hint);
      function sync() {
        const f = framing(bot.avatar);
        for (const c of controls) {
          c.input.value = f[c.key];
          c.value.value = c.format(f[c.key]);
          c.input.setAttribute("aria-valuetext", c.value.value);
        }
      }
      let drag;
      preview.onpointerdown = (event) => {
        if (event.button !== 0 || !image.naturalWidth) return;
        event.preventDefault();
        preview.setPointerCapture(event.pointerId);
        const rect = frameRect(image.naturalWidth, image.naturalHeight, bot.avatar);
        drag = { id: event.pointerId, x: event.clientX, y: event.clientY, ...framing(bot.avatar), dx: (image.naturalWidth - rect.side) / rect.side * 168, dy: (image.naturalHeight - rect.side) / rect.side * 168 };
      };
      preview.onpointermove = (event) => {
        if (!drag || event.pointerId !== drag.id) return;
        const clamp2 = (v) => Math.max(0, Math.min(1, v));
        update({ focusX: drag.dx ? clamp2(drag.focusX - (event.clientX - drag.x) / drag.dx) : drag.focusX, focusY: drag.dy ? clamp2(drag.focusY - (event.clientY - drag.y) / drag.dy) : drag.focusY });
      };
      preview.onpointerup = preview.onpointercancel = () => {
        drag = null;
      };
      preview.onwheel = (event) => {
        event.preventDefault();
        update({ zoom: Math.max(1, Math.min(4, framing(bot.avatar).zoom + (event.deltaY < 0 ? 0.08 : -0.08))) });
      };
      sync();
      return wrap;
    }
    async function loadLibrary(nextPage) {
      libraryPage = Math.max(0, nextPage);
      libraryLoading = true;
      draw();
      try {
        libraryData = await onLibrary({ action: "list", page: libraryPage });
        libraryPage = libraryData.page;
      } catch (error) {
        fail2(error);
      } finally {
        libraryLoading = false;
        draw();
      }
    }
    function draw() {
      if (disposed) return;
      const look = lookOf(bot), hasPhoto = Boolean(look.image);
      for (const [id, button4] of Object.entries(tabButtons)) button4.setAttribute("aria-selected", String(tab === id));
      body.replaceChildren();
      palette2 = null;
      artworkNote = null;
      shapeButtons.clear();
      colorButtons.clear();
      if (tab === "bot") {
        const pageCount = Math.ceil(PICKER_SHAPES.length / pageSize);
        page = Math.min(page, pageCount - 1);
        const visible = PICKER_SHAPES.slice(page * pageSize, (page + 1) * pageSize);
        const grid = el("div", "", "bt-shapes");
        grid.setAttribute("role", "group");
        grid.setAttribute("aria-label", "角色形象");
        for (let index = 0; index < visible.length; index += PICKER_COLUMNS) {
          const row3 = el("div", "", "bt-shape-row");
          for (const id of visible.slice(index, index + PICKER_COLUMNS)) {
            const label5 = shapeOf(id).label || id;
            const button4 = el("button", "", "bt-shape");
            button4.type = "button";
            button4.title = label5;
            button4.setAttribute("aria-label", label5);
            button4.setAttribute("aria-pressed", String(!hasPhoto && look.shape === id));
            const preview = mark({ shape: id, color: look.color }, 36);
            preview.dataset.color = look.color;
            preview.removeAttribute("data-live");
            button4.append(shapeRing(id, 36), preview);
            shapeButtons.set(id, button4);
            button4.onclick = () => choose2({ avatar: { shape: id } });
            row3.append(button4);
          }
          grid.append(row3);
        }
        const colors = el("div", "", "bt-colors");
        palette2 = colors;
        colors.setAttribute("role", "group");
        colors.setAttribute("aria-label", "角色颜色");
        for (const color of CHARACTER_COLORS) {
          const button4 = el("button", "", "bt-color");
          button4.type = "button";
          button4.title = color === "deepseek" ? "DriFox 蓝" : color;
          button4.setAttribute("aria-label", button4.title);
          button4.setAttribute("aria-pressed", String(look.color === color));
          const swatch = el("span");
          swatch.style.background = paintCss(color);
          button4.append(swatch);
          colorButtons.set(color, button4);
          button4.onclick = () => choose2({ color });
          colors.append(button4);
        }
        const pages = el("div", "", "bt-avatar-pages");
        const previous = el("button", "上一页", "bt-soft bt-soft-sm");
        previous.type = "button";
        previous.disabled = page === 0;
        previous.setAttribute("aria-label", "上一页头像");
        previous.onclick = () => {
          page = Math.max(0, page - 1);
          draw();
        };
        const indicator = el("span", `${page + 1} / ${pageCount}`, "bt-avatar-page-indicator");
        indicator.setAttribute("aria-live", "polite");
        const next = el("button", "下一页", "bt-soft bt-soft-sm");
        next.type = "button";
        next.disabled = page >= pageCount - 1;
        next.setAttribute("aria-label", "下一页头像");
        next.onclick = () => {
          page = Math.min(pageCount - 1, page + 1);
          draw();
        };
        pages.append(previous, indicator, next);
        body.append(grid, colors, pages);
        syncPalette(look);
      } else if (tab === "upload") {
        if (hasPhoto) body.append(framingEditor());
        const zone = el("button", "", "bt-dropzone pi-avatar-dropzone");
        zone.type = "button";
        zone.setAttribute("aria-label", hasPhoto ? "替换头像图片" : "上传头像图片");
        zone.onclick = () => file.click();
        zone.toggleAttribute("data-over", over);
        zone.ondragover = (event) => {
          event.preventDefault();
          over = true;
          zone.toggleAttribute("data-over", true);
        };
        zone.ondragleave = () => {
          over = false;
          zone.toggleAttribute("data-over", false);
        };
        zone.ondrop = (event) => {
          event.preventDefault();
          over = false;
          zone.toggleAttribute("data-over", false);
          upload(event.dataTransfer.files?.[0]);
        };
        zone.append(icon("ImageIcon"), el("span", "把图片拖到这里，或选择一张"), el("span", "PNG、JPEG、GIF 或 WebP · 最大 25 MB", "pi-avatar-filehint"));
        body.append(zone);
        const shapeRow = el("div", "", "pi-avatar-shapes"), shapeGroup = el("div", "", "bt-seg"), remove = el("button", "", "pi-avatar-remove");
        shapeGroup.setAttribute("role", "group");
        shapeGroup.setAttribute("aria-label", "头像形状");
        for (const [value, label5] of [["circle", "圆形"], ["rounded", "圆角"], ["square", "方形"]]) {
          const b = el("button", label5);
          b.type = "button";
          b.disabled = !hasPhoto;
          b.setAttribute("aria-pressed", String(hasPhoto && framing(bot.avatar).crop === value));
          b.onclick = () => {
            choose2({ avatar: { ...bot.avatar, crop: value } });
            draw();
          };
          shapeGroup.append(b);
        }
        remove.type = "button";
        remove.title = "移除图片";
        remove.setAttribute("aria-label", "移除图片");
        remove.append(icon("TrashIcon"));
        remove.disabled = !hasPhoto;
        remove.onclick = () => {
          uploadEpoch++;
          uploaded = null;
          choose2({ avatar: hasShape(bot.avatar?.shape) ? { shape: bot.avatar.shape } : null });
          draw();
        };
        shapeRow.append(el("span", "形状"), shapeGroup, remove);
        body.append(shapeRow);
        const candidate = !bot.avatar?.libraryId ? look.image : null;
        if (candidate) {
          const saveRow = el("div", "", "bt-avatar-library-save"), name = document.createElement("input");
          name.type = "text";
          name.maxLength = 80;
          name.placeholder = "头像名称";
          name.setAttribute("aria-label", "共享头像名称");
          name.value = uploaded?.name || "";
          const save = el("button", "保存到共享库", "bt-soft bt-soft-sm");
          save.type = "button";
          save.disabled = !name.value.trim();
          name.oninput = () => {
            save.disabled = !name.value.trim();
          };
          save.onclick = async () => {
            save.disabled = true;
            try {
              const data = await libraryImage(await framedAvatarImage(bot.avatar)), result = await onLibrary({ action: "add", name: name.value.trim(), ...data });
              uploaded = null;
              libraryData = null;
              tab = "library";
              libraryPage = Math.max(0, Math.ceil(result.total / 12) - 1);
              await loadLibrary(libraryPage);
            } catch (error) {
              fail2(error);
              save.disabled = false;
            }
          };
          saveRow.append(name, save);
          body.append(saveRow);
        }
      } else {
        if (libraryLoading && !libraryData) {
          body.append(el("div", "正在读取共享头像…", "bt-avatar-library-empty"));
          return;
        }
        const data = libraryData || { items: [], page: 0, pageCount: 1, total: 0 }, grid = el("div", "", "bt-library-grid");
        if (!data.items.length) grid.append(el("div", "共享头像库还是空的。可先在“上传”页保存头像。", "bt-avatar-library-empty"));
        for (const item of data.items) {
          const row3 = el("div", "", "bt-library-item"), pick = el("button", "", "bt-library-pick");
          pick.type = "button";
          pick.setAttribute("aria-label", "使用头像：" + item.name);
          pick.title = item.name;
          const img = document.createElement("img");
          img.src = item.thumbnail;
          img.alt = "";
          img.draggable = false;
          pick.append(img, el("span", item.name, "bt-library-name"));
          pick.onclick = async () => {
            pick.disabled = true;
            try {
              const selected2 = await onLibrary({ action: "get", id: item.id });
              choose2({ avatar: { libraryId: selected2.id, image: selected2.image } });
            } catch (error) {
              fail2(error);
            } finally {
              pick.disabled = false;
            }
          };
          row3.append(pick);
          if (item.used) {
            row3.append(el("span", "使用中 · " + item.used, "bt-library-used"));
          } else {
            const remove = el("button", "删除", "bt-soft bt-soft-sm");
            remove.type = "button";
            remove.setAttribute("aria-label", "删除共享头像：" + item.name);
            remove.onclick = async () => {
              remove.disabled = true;
              try {
                await onLibrary({ action: "delete", id: item.id });
                await loadLibrary(libraryPage);
              } catch (error) {
                fail2(error);
                remove.disabled = false;
              }
            };
            row3.append(remove);
          }
          grid.append(row3);
        }
        const pages = el("div", "", "bt-avatar-pages"), previous = el("button", "上一页", "bt-soft bt-soft-sm"), indicator = el("span", `${data.page + 1} / ${data.pageCount}`, "bt-avatar-page-indicator"), next = el("button", "下一页", "bt-soft bt-soft-sm");
        previous.type = next.type = "button";
        previous.disabled = data.page === 0;
        next.disabled = data.page >= data.pageCount - 1;
        previous.onclick = () => void loadLibrary(data.page - 1);
        next.onclick = () => void loadLibrary(data.page + 1);
        pages.append(previous, indicator, next);
        body.append(grid, pages);
      }
    }
    function onPaste(event) {
      if (tab !== "upload") return;
      const item = [...event.clipboardData?.files ?? []].find((entry) => entry.type.startsWith("image/"));
      if (item) {
        event.preventDefault();
        upload(item);
      }
    }
    function onKey(event) {
      if (event.key === "Escape") {
        event.stopPropagation();
        onClose();
      }
    }
    function onDown(event) {
      const path = event.composedPath();
      if (!path.includes(box2) && !path.includes(anchor)) onClose();
    }
    window.addEventListener("paste", onPaste);
    window.addEventListener("keydown", onKey, true);
    window.addEventListener("pointerdown", onDown, true);
    draw();
    if (tab === "library") void loadLibrary(0);
    return { node: box2, dispose() {
      disposed = true;
      uploadEpoch++;
      window.removeEventListener("paste", onPaste);
      window.removeEventListener("keydown", onKey, true);
      window.removeEventListener("pointerdown", onDown, true);
    } };
  }
  function avatarTrigger(bot, onOpen, size = 64, live = true) {
    const anchor = el("div", "", "bt-avatar-anchor");
    const trigger = el("button", "", "bt-avatar-trigger");
    trigger.type = "button";
    trigger.title = "更换头像";
    trigger.setAttribute("aria-label", "更换头像");
    trigger.setAttribute("aria-expanded", "false");
    trigger.style.width = size + "px";
    trigger.style.height = size + "px";
    trigger.append(mark(lookOf(bot), size, live));
    const pencil = el("span", "", "bt-avatar-pencil");
    pencil.setAttribute("aria-hidden", "true");
    pencil.append(icon("PencilIcon"));
    trigger.append(pencil);
    trigger.onclick = () => onOpen(anchor, trigger);
    anchor.append(trigger);
    return anchor;
  }

  return Object.freeze({
    el, icon, menuVisible, leaveMenu, createInteractionMotion, createListMotion, morphWidth, morphHeight,
    aboutContent, checkAttachmentBatch, releaseAttachmentDraft, createAttachmentComposer, attachmentCard,
    createMessageAttachments, toolRecord, isWorkingStatus, workingJobs, createWorkingStatus,
    createVoiceView, createVoice, createDictationView, createMicrophoneSettings, INKS, ACCENT_INKS, isHex,
    luminance, inkText, MAIN_LOOK, defaultColor, colorOf, lookOf, clusterSeats, avatarImage, mark,
    avatarEditor, avatarTrigger, download, base64Of
  });
})();
