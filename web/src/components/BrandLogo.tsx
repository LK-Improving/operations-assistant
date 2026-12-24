import React from 'react';

export const BrandLogo: React.FC = () => (
  <div
    className="w-9 h-9 rounded-md bg-sidebar-active border border-on-sidebar/20 shadow-sm flex items-center justify-center shrink-0"
    aria-hidden="true"
  >
    <svg width="20" height="20" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">
      <circle cx="12" cy="12" r="9.25" stroke="#FFFFFF" strokeOpacity="0.38" strokeWidth="1.5" />
      <path
        d="M12 2.75V4.5M12 19.5V21.25M2.75 12H4.5M19.5 12H21.25"
        stroke="#FFFFFF"
        strokeOpacity="0.55"
        strokeWidth="1.5"
        strokeLinecap="round"
      />
      <path
        d="M15.8 8.2L13.5 13.5L8.2 15.8L10.5 10.5L15.8 8.2Z"
        stroke="#FFFFFF"
        strokeWidth="1.6"
        strokeLinejoin="round"
      />
      <path d="M15.8 8.2L13.5 13.5L10.5 10.5L15.8 8.2Z" fill="#FFFFFF" />
      <circle cx="12" cy="12" r="1.1" fill="#123128" />
    </svg>
  </div>
);
