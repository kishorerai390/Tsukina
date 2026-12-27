import Link from "next/link";

export function Footer() {
  return (
    <footer className="border-t border-white/10 bg-[#05070e]">
      <div className="mx-auto flex max-w-7xl flex-col items-center justify-between gap-4 px-4 py-8 text-sm text-slate-400 sm:flex-row sm:px-6 lg:px-8">
        <div className="flex items-center gap-2">
          <span className="font-semibold text-white">Tsukina</span>
          <span>— Live Discord Management Platform</span>
        </div>
        <div className="flex flex-wrap items-center gap-6">
          <Link href="/features" className="hover:text-white">
            Features
          </Link>
          <Link href="/commands" className="hover:text-white">
            Commands
          </Link>
          <Link href="/documentation" className="hover:text-white">
            Documentation
          </Link>
          <Link href="/status" className="hover:text-white">
            Status
          </Link>
          <Link href="/support" className="hover:text-white">
            Support
          </Link>
        </div>
      </div>
    </footer>
  );
}
