import type { Config } from "tailwindcss";
const config: Config = {
  content: ["./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        ink: { 50: "#f6f7f9", 100: "#eceef2", 200: "#d5d9e2", 300: "#b0b8c9", 400: "#8591aa", 500: "#66738f", 600: "#515c76", 700: "#434b60", 800: "#3a4152", 900: "#1e2230" },
        brand: { 50: "#eef4ff", 100: "#dbe6fe", 500: "#3b5bdb", 600: "#2f4ac0", 700: "#273d9c" },
      },
      fontFamily: { sans: ["Inter", "system-ui", "Segoe UI", "Nirmala UI", "Noto Sans Devanagari", "sans-serif"] },
    },
  },
  plugins: [],
};
export default config;
