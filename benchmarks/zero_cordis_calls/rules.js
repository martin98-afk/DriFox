// 单价以分为单位。订单编号决定件数、会员等级和配送区域。
function subtotal(n) {
  return (399 + (n % 137)) * (1 + (n % 9))
}
function member(cents, n) {
  return n % 3 === 0 ? Math.floor((cents * 90) / 100) : cents
}
function freight(cents, n) {
  return cents >= 2500 ? cents : cents + (n % 5 === 0 ? 900 : 500)
}
function promo(cents, n) {
  return n % 3 === 0 ? Math.floor((cents * 75) / 100) : cents
}
