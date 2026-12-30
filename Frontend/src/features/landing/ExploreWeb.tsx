import { useState } from 'react';
import { ArrowRight, ArrowUpRight, Globe, Plus } from 'lucide-react';

const years = [2017, 2018, 2019, 2020, 2021];
// Snapshot of the linked World Bank series, in years. Keep the chart on
// a labeled 82–83 scale so the small changes remain visible.
const values = [82.58, 82.68, 82.83, 82.18, 82.32];
const points = values.map((value, i) => [54 + 94 * i, 25 + (83 - value) * 150]);
const question = 'Show a line chart of life expectancy at birth in France from 2017 to 2021 using the World Bank.';
const faq = [
  ['Can I try it without an account?', 'Choose “Continue as guest” on either sign-in page and enter a nickname. You can explore the live web without sharing an email. Create an account to upload files.'],
  ['Which files can I use?', 'Upload CSV or Excel (.xlsx) files to compare figures, or a PDF to ask questions about its contents. Select the relevant files before asking.'],
  ['Can I change how an answer looks?', 'Use the view buttons above a chart to see the same figures in a different format. The available views depend on the data. You can also ask a follow-up in the same chat.'],
  ['How do I check the numbers?', 'Open Sources under a web answer to review its references. For a spreadsheet answer, open Show the query to inspect the SQL and sample rows when available.'],
];

export function ExploreWeb({ onTry }: { onTry: (question: string) => void }) {
  const [index, setIndex] = useState(2);
  return (
    <>
      <section id="explore" className="bl-band bl-explore bl-reveal" aria-labelledby="explore-title">
        <div className="bl-band__inner">
          <div className="bl-trace__copy">
            <span className="bl-pill bl-pill--accent"><Globe size={15} /> Live web</span>
            <h2 id="explore-title">No spreadsheet? Start with the web.</h2>
            <p className="bl-band__sub">How did life expectancy in France change over five years? Pick a year in this sample, then check the figures at the source.</p>
            <button type="button" className="bl-btn bl-btn--solid bl-btn--lg" onClick={() => onTry(question)}>
              Try this question <ArrowRight size={16} />
            </button>
          </div>
          <figure className="bl-web-figure">
            <figcaption>Life expectancy at birth · France</figcaption>
            <div aria-live="polite"><strong>{values[index].toFixed(2)}</strong> years in {years[index]}</div>
            <svg viewBox="0 0 456 200" aria-hidden="true">
              {[83, 82.5, 82].map((v,i) => (
                <g key={v} transform={`translate(0 ${25 + i * 75})`}>
                  <text y="5" fill="currentColor">{v}</text>
                  <path d="M48 0H446" stroke="var(--bl-line-strong)" strokeDasharray="4 5" />
                </g>
              ))}
              <polyline points={points.map(p => p.join(',')).join(' ')} stroke="var(--bl-accent)" strokeWidth="3" fill="none" strokeLinejoin="round" />
              {points.map(([x,y], i) => (
                <g key={x}>
                  {index === i && <path d={`M${x} ${y}V175`} stroke="var(--bl-accent)" strokeDasharray="3 4" />}
                  <circle cx={x} cy={y} r={index === i ? 8 : 5} fill={index === i ? '#ff812c' : 'var(--bl-accent)'} stroke="var(--bl-surface)" strokeWidth="2" />
                  <rect x={x-27} width="54" height="200" fill="transparent" onClick={() => setIndex(i)} />
                </g>
              ))}
            </svg>
            <div className="bl-year" role="group" aria-label="Explore by year">
              {years.map((y, i) => <button key={y} type="button" aria-pressed={index === i} onClick={() => setIndex(i)}>{y}</button>)}
            </div>
            <a href="https://api.worldbank.org/v2/country/FRA/indicator/SP.DYN.LE00.IN?format=json&per_page=100" target="_blank" rel="noreferrer">
              Source · World Bank <ArrowUpRight size={14} />
            </a>
          </figure>
        </div>
      </section>
      <section id="faq" className="bl-band bl-faq bl-reveal" aria-labelledby="faq-title">
        <div className="bl-band__inner">
          <header className="bl-band__head"><h2 id="faq-title">Before you start</h2></header>
          {faq.map(([q, answer]) => (
            <details key={q}>
              <summary>{q}<Plus size={20} aria-hidden="true" /></summary>
              <p>{answer}</p>
            </details>
          ))}
        </div>
      </section>
    </>
  );
}
