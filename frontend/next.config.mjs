/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: false, // the collaborative editor opens exactly one socket per mount
  poweredByHeader: false,
  async headers() {
    return [{ source: "/:path*", headers: [
      { key: "X-Content-Type-Options", value: "nosniff" },
      { key: "Referrer-Policy", value: "no-referrer" },
    ] }];
  },
};
export default nextConfig;
