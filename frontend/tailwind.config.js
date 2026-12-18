/** @type {import('tailwindcss').Config} */
export default {
  content: [
    "./index.html",
    "./src/**/*.{js,ts,jsx,tsx}",
  ],
  darkMode: 'class',
  theme: {
    extend: {
      colors: {
        // Warm Alabaster -> Bone -> Stone -> Slate -> Obsidian neutral ramp
        // (docs/brand-kit/tokens.css & THEME.md "Greys"). Never cool blue-cast gray.
        neutral: {
          50: '#F6F4EF',  // Alabaster (light page ground)
          100: '#ECE8DF', // Bone (subtle wells, light hairlines)
          200: '#D8D3C8', // Stone (light card borders)
          300: '#C2BDB2',
          400: '#969894',
          500: '#686B68', // Slate (secondary copy, WCAG AA on Alabaster)
          600: '#4A4D4B',
          700: '#363937',
          800: '#252826', // Obsidian hairline border (dark mode)
          900: '#171918', // Obsidian primary ink
          950: '#0A0B0A', // Matte Obsidian dark page ground
        },
        // Signature brand anchor — reserved for flagship packaging, app icon,
        // and landing/brand CTA moments (in-app chrome stays monochrome).
        pine: {
          DEFAULT: '#1C3D32',
          hover: '#153027',
          dark: '#244D3F',
          darkHover: '#2C5E4D',
        },
        sage: {
          DEFAULT: '#5E8373',
          dark: '#7AA694',
        },
        // Harmonized botanical semantic scales (docs/brand-kit/tokens.css &
        // panelKit.tsx GOOD/OK/BAD). Overrides Tailwind's neon-mint green-400
        // (#4ADE80) and saturated defaults so every semantic badge/figure reads
        // calmly on both Alabaster paper and pure-black dark panels.
        green: {
          50: '#F1F7F4',
          100: '#E4F0EB',
          200: '#C5DFD3',
          300: '#8EC4AD',
          400: '#5FA88A',
          500: '#3A916E',
          600: '#2B6B54',
          700: '#235744',
          800: '#1C3D32',
          900: '#142C24',
          950: '#0C1B16',
        },
        emerald: {
          50: '#F1F7F4',
          100: '#E4F0EB',
          200: '#C5DFD3',
          300: '#8EC4AD',
          400: '#5FA88A',
          500: '#3A916E',
          600: '#2B6B54',
          700: '#235744',
          800: '#1C3D32',
          900: '#142C24',
          950: '#0C1B16',
        },
        amber: {
          50: '#FAF5EC',
          100: '#F7EFE2',
          200: '#EBDBBE',
          300: '#E0C08B',
          400: '#D9A45B',
          500: '#C88A2E',
          600: '#9C6219',
          700: '#804F14',
          800: '#6B4214',
          900: '#4F300F',
          950: '#2E1B08',
        },
        red: {
          50: '#FAF1EF',
          100: '#F7E6E3',
          200: '#EBC9C2',
          300: '#E59B90',
          400: '#DF6E5E',
          500: '#CC5243',
          600: '#B44332',
          700: '#933528',
          800: '#742A20',
          900: '#551F18',
          950: '#33120E',
        },
      },
      fontFamily: {
        // Overrides Tailwind's default sans/mono stacks, so every existing
        // `font-sans`/`font-mono` class and the unstyled default all resolve
        // to Geist Mono — one typeface across chrome, labels, tables & numbers.
        sans: ['Geist Mono Variable', 'ui-monospace', 'SFMono-Regular', 'Menlo', 'monospace'],
        mono: ['Geist Mono Variable', 'ui-monospace', 'SFMono-Regular', 'Menlo', 'monospace'],
        // Long-form narrative prose only (`.prose-body` in index.css).
        body: ['Geist Variable', 'ui-sans-serif', 'system-ui', '-apple-system', 'sans-serif'],
        // Brand wordmark (`autome`) and display lockups (docs/brand-kit/).
        brand: ['Plus Jakarta Sans Variable', 'Geist Variable', 'ui-sans-serif', 'system-ui', '-apple-system', 'sans-serif'],
        // Explicit color emoji stack so Linux monospace fallbacks (e.g. Adwaita
        // Mono claiming U+1F642 / U+1F610) don't hijack emoji glyphs.
        emoji: ['Apple Color Emoji', 'Segoe UI Emoji', 'Noto Color Emoji', 'sans-serif'],
      },
    },
  },
  plugins: [],
}
