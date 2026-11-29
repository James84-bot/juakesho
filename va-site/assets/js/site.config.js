/* ==========================================================================
   SITE CONFIG — edit this file to change contact details, links, hours,
   pricing and sample-content flags across every page.

   How it works: any element with data-site="path.to.value" gets its text
   replaced with the value below; data-site-href="..." sets a link. See
   README.md → "Editing content" for the full list.
   ========================================================================== */
window.SITE_CONFIG = {
  /* Brand ------------------------------------------------------------------ */
  businessName: "Keel",
  tagline: "Virtual Assistance",
  ownerName: "[Your Name]",           // used on the About page and form replies
  ownerRole: "Founder & Lead Virtual Assistant",

  /* Contact ---------------------------------------------------------------- */
  email: "hello@yourdomain.com",
  // International format, digits only, no "+" or spaces. Example: 254712345678
  whatsappNumber: "254700000000",
  whatsappDisplay: "+254 700 000 000",
  whatsappMessage: "Hi, I found your website and I'd like to talk about virtual assistance support.",
  linkedinUrl: "https://www.linkedin.com/in/your-profile",
  linkedinHandle: "in/your-profile",
  bookingUrl: "",                     // optional: Calendly / Cal.com link. Leave "" to hide booking buttons.

  /* Availability ----------------------------------------------------------- */
  timezoneLabel: "EAT (UTC+3)",
  responseTime: "within one business day",
  hours: [
    { days: "Monday – Friday", time: "08:00 – 17:00" },
    { days: "Saturday", time: "09:00 – 12:00" },
    { days: "Sunday & public holidays", time: "Closed" }
  ],
  overlapNote: "Overlaps with UK and European business hours, and US East Coast mornings.",

  /* Contact form ------------------------------------------------------------
     Leave formEndpoint empty to open the visitor's email app with the
     message pre-filled (works on any static host, no account needed).
     For direct submissions, paste a free endpoint from Formspree
     (https://formspree.io) or Web3Forms (https://web3forms.com).        */
  formEndpoint: "",
  web3formsAccessKey: "",             // only if you use Web3Forms

  /* Pricing -----------------------------------------------------------------
     All amounts are SAMPLE figures. Set your own, then set
     pricingIsSample to false to hide the "sample pricing" notice.       */
  currencySymbol: "$",
  currencyCode: "USD",
  pricingIsSample: true,
  pricing: {
    starter:      { monthly: "390",   hours: "10",  hourlyEquivalent: "39" },
    professional: { monthly: "720",   hours: "20",  hourlyEquivalent: "36" },
    dedicated:    { monthly: "2,400", hours: "80",  hourlyEquivalent: "30" },
    hourly:       { rate: "42", minimum: "5" }
  },

  /* Sample-content flags ----------------------------------------------------
     Set to false once you replace the sample content with real content. */
  testimonialsAreSample: true,
  showTestimonials: true
};
