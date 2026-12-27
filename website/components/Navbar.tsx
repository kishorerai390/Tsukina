"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState } from "react";
import { getLoginUrl } from "@/lib/api";

const NAV_LINKS = [
  { href: "/", label: "Home", sectionId: "home" },
  { href: "/features", label: "Features", sectionId: "features" },
  { href: "/dashboard", label: "Dashboard", sectionId: "dashboard-preview" },
  { href: "/commands", label: "Commands", sectionId: null },
  { href: "/documentation", label: "Docs", sectionId: null },
  { href: "/support", label: "Support", sectionId: null },
];

export function Navbar() {
  const pathname = usePathname();
  const [open, setOpen] = useState(false);
  const [activeSection, setActiveSection] = useState<string>("home");

  useEffect(() => {
    if (pathname !== "/") return;
    const ids = ["home", "features", "dashboard-preview"];
    const observer = new IntersectionObserver(
      (entries) => {
        const visible = entries
          .filter((e) => e.isIntersecting)
          .sort((a, b) => b.intersectionRatio - a.intersectionRatio);
        if (visible[0]?.target?.id) {
          setActiveSection(visible[0].target.id);
        }
      },
      { rootMargin: "-25% 0px -45% 0px", threshold: [0.1, 0.35, 0.6] }
    );
    for (const id of ids) {
      const el = document.getElementById(id);
      if (el) observer.observe(el);
    }
    return () => observer.disconnect();
  }, [pathname]);

  return (
    <header className="fixed inset-x-0 top-4 z-50 px-4">
      <div className="glass-nav mx-auto flex h-14 max-w-6xl items-center justify-between rounded-full px-3 sm:px-4">
        <Link href="/" className="flex items-center gap-2.5 pl-1">
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img
            src="/tsukina-logo.jpg"
            alt="Tsukina"
            className="h-8 w-8 rounded-lg object-cover ring-1 ring-white/20"
          />
          <span className="text-base font-semibold tracking-tight text-white">
            tsukina.
          </span>
        </Link>

        <nav className="hidden items-center gap-1 md:flex">
          {NAV_LINKS.map((link) => {
            const active =
              pathname === "/"
                ? link.sectionId === activeSection
                : link.href === "/"
                ? false
                : pathname === link.href || pathname.startsWith(`${link.href}/`);
            return (
              <Link
                key={link.href}
                href={link.href}
                className={`rounded-full px-3.5 py-1.5 text-sm font-medium transition-colors ${
                  active
                    ? "bg-white/20 text-white shadow-sm"
                    : "text-neutral-200/80 hover:bg-white/10 hover:text-white"
                }`}
              >
                {link.label}
              </Link>
            );
          })}
        </nav>

        <div className="hidden items-center md:flex">
          <a
            href={getLoginUrl()}
            className="rounded-full border border-white/25 bg-white/5 px-4 py-1.5 text-sm font-medium text-white transition-colors hover:bg-white/15"
          >
            Connect with Discord ↗
          </a>
        </div>

        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          className="inline-flex items-center justify-center rounded-full border border-white/20 px-3 py-1 text-xs font-medium text-neutral-200 hover:bg-white/10 md:hidden"
          aria-label="Toggle navigation menu"
        >
          {open ? "Close" : "Menu"}
        </button>
      </div>

      {open && (
        <div className="glass-nav mx-auto mt-2 max-w-6xl rounded-2xl p-3 md:hidden">
          <div className="flex flex-col gap-1">
            {NAV_LINKS.map((link) => (
              <Link
                key={link.href}
                href={link.href}
                onClick={() => setOpen(false)}
                className="rounded-xl px-3 py-2 text-sm font-medium text-neutral-100 hover:bg-white/10"
              >
                {link.label}
              </Link>
            ))}
            <a
              href={getLoginUrl()}
              onClick={() => setOpen(false)}
              className="mt-1 rounded-full border border-white/25 bg-white/10 px-4 py-2 text-center text-sm font-medium text-white"
            >
              Connect with Discord ↗
            </a>
          </div>
        </div>
      )}
    </header>
  );
}
