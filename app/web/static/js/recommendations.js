const recommendationFilters = document.getElementById("recommendation-filters");

recommendationFilters?.addEventListener("change", ({ target }) => {
  if (target.matches("[data-recommendation-autosubmit]")) recommendationFilters.requestSubmit();
});
