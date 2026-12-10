// The page around a share: the EP mark at the top, a rule, a footer.

const base = "/share";

export function Frame({ children }: { children: React.ReactNode }) {
  return (
    <div className="frame">
      <header className="masthead">
        <div className="brand">
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img src={`${base}/ep.png`} alt="EP" width={44} height={44} />
        </div>
      </header>
      <main>{children}</main>
      <footer className="colophon">Shared from EP</footer>
    </div>
  );
}
