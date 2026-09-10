/* OrcaMet analytics — Google Analytics 4 with Consent Mode v2.
 *
 * SETUP: replace the placeholder below with your GA4 Measurement ID
 * (Google Analytics > Admin > Data streams > Web > Measurement ID).
 * Until it is replaced, no remote script is loaded and no data is sent.
 */
const GA_MEASUREMENT_ID = "G-XXXXXXXXXX";

window.dataLayer = window.dataLayer || [];
function gtag() {
  dataLayer.push(arguments);
}
window.gtag = gtag;

/* Deny everything until the visitor consents. The Silktide banner's
   "analytics" type is mapped to analytics_storage and flips this to
   "granted" via gtag('consent', 'update', ...) when accepted. */
gtag("consent", "default", {
  ad_storage: "denied",
  ad_user_data: "denied",
  ad_personalization: "denied",
  analytics_storage: "denied",
  functionality_storage: "denied",
  personalization_storage: "denied",
  security_storage: "granted",
  wait_for_update: 500,
});

gtag("js", new Date());

const GA_PLACEHOLDER = "G-XXXXXXXXXX";
const GA_READY =
  GA_MEASUREMENT_ID !== GA_PLACEHOLDER &&
  /^G-[A-Z0-9]{6,}$/.test(GA_MEASUREMENT_ID);

if (GA_READY) {
  gtag("config", GA_MEASUREMENT_ID, {
    anonymize_ip: true,
    /* Consent Mode still pings Google with cookieless signals when denied.
       Set to false if you would rather send nothing at all pre-consent. */
    ads_data_redaction: true,
  });

  const s = document.createElement("script");
  s.async = true;
  s.src =
    "https://www.googletagmanager.com/gtag/js?id=" +
    encodeURIComponent(GA_MEASUREMENT_ID);
  document.head.appendChild(s);
} else {
  console.info("[OrcaMet] Analytics idle — set GA_MEASUREMENT_ID in js/analytics.js");
}
