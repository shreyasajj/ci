// Two small functions: the unit tests cover the first, the component tests the second.

/** Return the upper-case initials of a name. */
export function initials(name) {
  const words = name.split(/\s+/).filter(Boolean);
  const letters = words.map((word) => word[0]);
  return letters.join("").toUpperCase();
}

/** Return text in upper case with an exclamation mark. */
export function shout(text) {
  const stripped = text.trim();
  const loud = stripped.toUpperCase();
  return `${loud}!`;
}
