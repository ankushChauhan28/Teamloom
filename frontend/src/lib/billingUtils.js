export function isPaymentPending(user) {
  if (!user || user.is_internal) return false;
  return !user.subscription_status || user.subscription_status === 'pending_payment';
}
