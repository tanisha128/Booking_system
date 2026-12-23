const PHONE = /^\+[1-9]\d{6,14}$/;

/** "+91 98765-43210" → "+919876543210". Null if it isn't an international number. */
export function normalizePhone(raw: string): string | null {
  const phone = raw.replace(/[\s\-().]/g, "");
  return PHONE.test(phone) ? phone : null;
}
