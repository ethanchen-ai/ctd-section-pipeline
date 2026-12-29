# GitHub Pages Deployment & Google Search Console Guide

## 1. GitHub Pages Setup (`gh-pages` branch, `/docs` folder)

1. Push the `gh-pages` branch containing `docs/` to GitHub.
2. Open the repository on GitHub and go to **Settings → Pages**.
3. Under **Build and deployment**:
   - **Source**: Deploy from a branch
   - **Branch**: `gh-pages`
   - **Folder**: `/docs`
4. Save and wait for the Pages build to finish. The site will be served at:
   `https://ethanchen-ai.github.io/ctd-section-pipeline/`

Notes:
- `docs/.nojekyll` is included so GitHub Pages serves static HTML/CSS/SVG/WebP directly without Jekyll processing.
- All internal links use relative paths (`./`, `../`, `getting-started/`, `zh-tw/`) so navigation works under the `/ctd-section-pipeline/` subpath.

## 2. Google Search Console (GSC) Verification

1. Open [Google Search Console](https://search.google.com/search-console) and add a **URL prefix** property for:
   `https://ethanchen-ai.github.io/ctd-section-pipeline/`
2. Choose the **HTML tag** verification method and copy the `content` token.
3. In all 10 HTML files under `docs/`, uncomment the placeholder in `<head>` and replace `YOUR_GSC_VERIFICATION_TOKEN`:
   ```html
   <meta name="google-site-verification" content="YOUR_GSC_VERIFICATION_TOKEN" />
   ```
4. Commit and push the updated `docs/` files to `gh-pages`, wait for GitHub Pages to redeploy, and click **Verify** in Google Search Console.
5. In Search Console → **Sitemaps**, submit:
   `https://ethanchen-ai.github.io/ctd-section-pipeline/sitemap.xml`
