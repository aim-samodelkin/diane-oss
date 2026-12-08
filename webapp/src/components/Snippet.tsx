const START = String.fromCharCode(2);
const STOP = String.fromCharCode(3);

/** Сниппет поиска: найденные слова между \u0002 и \u0003 — в <mark>, остальное — текстом. */
export function Snippet({ text }: { text: string }) {
  const parts: { mark: boolean; text: string }[] = [];
  for (const chunk of text.split(START)) {
    const stop = chunk.indexOf(STOP);
    if (stop < 0) {
      parts.push({ mark: false, text: chunk });
    } else {
      parts.push({ mark: true, text: chunk.slice(0, stop) });
      parts.push({ mark: false, text: chunk.slice(stop + 1) });
    }
  }
  return (
    <>
      {parts.map((p, k) =>
        p.mark ? <mark key={k}>{p.text}</mark> : p.text ? <span key={k}>{p.text}</span> : null,
      )}
    </>
  );
}
