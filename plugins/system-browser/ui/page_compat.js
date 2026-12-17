/* 远端网页兼容补丁：Servo 尚未实现 IntersectionObserver。
 * GitHub 的 include-fragment 等自定义元素会在构造函数里直接 new IntersectionObserver，
 * 缺少实现会让元素升级失败，贡献图等懒加载区块不会发起请求。 */
(function () {
  'use strict';
  if (typeof window.IntersectionObserver !== 'undefined' && window.IntersectionObserver) {
    return;
  }

  var EMPTY_RECT = { x: 0, y: 0, top: 0, left: 0, right: 0, bottom: 0, width: 0, height: 0 };

  function toNumber(value) {
    var number = parseFloat(value);
    return isNaN(number) ? 0 : number;
  }

  function parseRootMargin(value) {
    var parts = String(value || '0px').trim().split(/\s+/);
    if (parts.length === 1) parts = [parts[0], parts[0], parts[0], parts[0]];
    else if (parts.length === 2) parts = [parts[0], parts[1], parts[0], parts[1]];
    else if (parts.length === 3) parts = [parts[0], parts[1], parts[2], parts[1]];
    else if (parts.length > 4) parts = parts.slice(0, 4);
    return [toNumber(parts[0]), toNumber(parts[1]), toNumber(parts[2]), toNumber(parts[3])];
  }

  function toPlainRect(rect) {
    return {
      x: rect.x,
      y: rect.y,
      top: rect.top,
      left: rect.left,
      right: rect.right,
      bottom: rect.bottom,
      width: rect.width,
      height: rect.height,
    };
  }

  function elementRect(element) {
    return toPlainRect(element.getBoundingClientRect());
  }

  function rootRect(observer) {
    var root = observer.root;
    try {
      if (root && root.nodeType === 1) {
        return elementRect(root);
      }
    } catch (_error) {}
    var width = window.innerWidth || document.documentElement.clientWidth || 0;
    var height = window.innerHeight || document.documentElement.clientHeight || 0;
    return { x: 0, y: 0, top: 0, left: 0, right: width, bottom: height, width: width, height: height };
  }

  function intersect(target, root, margin) {
    var left = Math.max(target.left, root.left - margin[3]);
    var top = Math.max(target.top, root.top - margin[0]);
    var right = Math.min(target.right, root.right + margin[1]);
    var bottom = Math.min(target.bottom, root.bottom + margin[2]);
    if (left > right || top > bottom) {
      return null;
    }
    return {
      x: left,
      y: top,
      top: top,
      left: left,
      right: right,
      bottom: bottom,
      width: right - left,
      height: bottom - top,
    };
  }

  function IntersectionObserver(callback, options) {
    if (!(this instanceof IntersectionObserver)) {
      throw new TypeError("Failed to construct 'IntersectionObserver': Please use the 'new' operator.");
    }
    if (typeof callback !== 'function') {
      throw new TypeError("Failed to construct 'IntersectionObserver': callback must be a function.");
    }
    options = options || {};
    this.root = options.root || null;
    this.rootMargin = options.rootMargin || '0px';
    var threshold = options.threshold;
    if (threshold === undefined) threshold = [0];
    else if (Object.prototype.toString.call(threshold) === '[object Array]') threshold = threshold.slice();
    else threshold = [threshold];
    this.thresholds = threshold;
    this._callback = callback;
    this._margin = parseRootMargin(this.rootMargin);
    this._targets = [];
    this._records = [];
    this._scheduled = false;
    this._listening = false;
    this._onChange = this._schedule.bind(this);
  }

  IntersectionObserver.prototype._schedule = function () {
    if (this._scheduled) return;
    this._scheduled = true;
    var self = this;
    window.setTimeout(function () {
      self._scheduled = false;
      self._check();
    }, 0);
  };

  IntersectionObserver.prototype._listen = function () {
    if (this._listening) return;
    this._listening = true;
    window.addEventListener('scroll', this._onChange, true);
    window.addEventListener('resize', this._onChange, true);
    window.addEventListener('load', this._onChange, true);
    if (this.root && this.root.nodeType === 1) {
      this.root.addEventListener('scroll', this._onChange, true);
    }
  };

  IntersectionObserver.prototype._unlisten = function () {
    if (!this._listening) return;
    this._listening = false;
    window.removeEventListener('scroll', this._onChange, true);
    window.removeEventListener('resize', this._onChange, true);
    window.removeEventListener('load', this._onChange, true);
    if (this.root && this.root.nodeType === 1) {
      this.root.removeEventListener('scroll', this._onChange, true);
    }
  };

  IntersectionObserver.prototype._check = function () {
    if (!this._targets.length) return;
    var root = rootRect(this);
    var timestamp = window.performance && performance.now ? performance.now() : Date.now();
    var entries = [];
    for (var i = 0; i < this._targets.length; i++) {
      var item = this._targets[i];
      var rect = elementRect(item.element);
      var area = rect.width * rect.height;
      var intersection = intersect(rect, root, this._margin);
      var ratio = 0;
      if (intersection) {
        ratio = area > 0 ? (intersection.width * intersection.height) / area : 1;
      }
      var intersecting = !!(intersection && (area === 0 || ratio > 0));
      var changed = item.ratio === undefined || intersecting !== item.intersecting;
      if (!changed && Math.abs(ratio - item.ratio) > 1e-6) {
        for (var t = 0; t < this.thresholds.length; t++) {
          var value = this.thresholds[t];
          if ((item.ratio < value) !== (ratio < value)) {
            changed = true;
            break;
          }
        }
      }
      if (!changed) continue;
      item.ratio = ratio;
      item.intersecting = intersecting;
      entries.push({
        target: item.element,
        isIntersecting: intersecting,
        intersectionRatio: ratio,
        boundingClientRect: rect,
        intersectionRect: intersection || EMPTY_RECT,
        rootBounds: root,
        time: timestamp,
      });
    }
    if (!entries.length) return;
    this._records = this._records.concat(entries);
    this._deliver();
  };

  IntersectionObserver.prototype._deliver = function () {
    if (!this._records.length) return;
    var entries = this._records;
    this._records = [];
    this._callback(entries, this);
  };

  IntersectionObserver.prototype.observe = function (target) {
    for (var i = 0; i < this._targets.length; i++) {
      if (this._targets[i].element === target) return;
    }
    this._targets.push({ element: target, ratio: undefined, intersecting: undefined });
    this._listen();
    this._schedule();
  };

  IntersectionObserver.prototype.unobserve = function (target) {
    for (var i = 0; i < this._targets.length; i++) {
      if (this._targets[i].element === target) {
        this._targets.splice(i, 1);
        break;
      }
    }
    if (!this._targets.length) {
      this._records = [];
      this._unlisten();
    }
  };

  IntersectionObserver.prototype.disconnect = function () {
    this._targets = [];
    this._records = [];
    this._unlisten();
  };

  IntersectionObserver.prototype.takeRecords = function () {
    var records = this._records;
    this._records = [];
    return records;
  };

  window.IntersectionObserver = IntersectionObserver;
})();
