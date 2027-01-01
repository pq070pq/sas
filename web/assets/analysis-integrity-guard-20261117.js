/* SAS PRO analysis integrity guard — never display trade levels when technical data is invalid. */
(function () {
  'use strict';
  if (window.__sasAnalysisIntegrityGuard) return;
  window.__sasAnalysisIntegrityGuard = true;

  const originalQualityRenderer = window.renderSasQualityPanel;
  const originalPrune = window.pruneUnavailableAnalysis;

  function qualityFailure(classification, tech) {
    const c = classification && typeof classification === 'object' ? classification : {};
    const t = tech && typeof tech === 'object' ? tech : {};
    const checks = c.quality_checks && typeof c.quality_checks === 'object' ? c.quality_checks : {};
    const daily = checks.daily_candles;
    const dailyFailed = daily === false || (daily && typeof daily === 'object' && daily.pass === false);
    const status = String(c.status || t.status || '').toLowerCase();
    const failed = c.quality_data_available === false || t.quality_data_available === false ||
      Boolean(c.quality_error || t.quality_error) || dailyFailed ||
      status === 'insufficient_data' || status === 'insufficient_daily_candles';
    if (!failed) return null;
    return String(c.quality_error || t.quality_error ||
      (dailyFailed ? 'الشموع اليومية غير كافية لحساب المؤشرات.' :
        'لم يؤكد محرك SAS PRO اكتمال بيانات التقييم الفني.')).slice(0, 240);
  }

  window.sasQualityFailure = qualityFailure;

  if (typeof originalQualityRenderer === 'function') {
    window.renderSasQualityPanel = function (classification, tech, quote, entry, stop, target1, rr) {
      const error = qualityFailure(classification, tech);
      window.__sasQualityDataUnavailable = Boolean(error);
      if (!error) return originalQualityRenderer(classification, tech, quote, entry, stop, target1, rr);

      const c = Object.assign({}, classification || {}, {
        quality_score: null, score: null, stars: null, risk_score: null,
        conditional_plan: {}, breakout_level: null, stop_loss: null,
        quality_data_available: false, quality_error: error,
        risk_level: 'غير قابل للتقييم', risk_score: null, risk_emoji: null,
        trading_style: null, type: 'غير محدد', behavior: 'غير قابل للتقييم',
        recommendation: 'غير قابل للتقييم — لا تعتمد على أي إشارة حتى تكتمل البيانات.'
      });
      const t = Object.assign({}, tech || {}, {
        quality_score: null, score: null, stars: null, risk_score: null,
        conditional_plan: {}, price: null, exit: null, stop: null,
        stop_loss: null, targets: [], target1: null, target2: null,
        risk_reward: null, quality_data_available: false, quality_error: error,
        risk_level: 'غير قابل للتقييم', risk_score: null, risk_emoji: null,
        recommendation: 'غير قابل للتقييم — لا تعتمد على أي إشارة حتى تكتمل البيانات.'
      });
      let html = originalQualityRenderer(c, t, quote, null, null, null, '—');
      html = html.replace(/<span class="sas-risk-pill">[\s\S]*?<\/span>/, '<span class="sas-risk-pill">⚪ الخطورة غير متاحة</span>');
      html = html.replace(/<div class="sas-risk-message">[\s\S]*?<\/div>/, '<div class="sas-risk-message"><b>⚪ تقييم الخطورة متوقف</b><p>لا يمكن تصنيف مستوى الخطورة قبل اكتمال بيانات الشموع والمؤشرات الأساسية.</p></div>');
      html = html.replace(/<section class="sas-quality-panel([^"]*)"/, '<section class="sas-quality-panel sas-quality-data-incomplete$1"');
      const warning = '<div class="sas-quality-error" role="alert"><b>⚠️ التقييم الفني متوقف لحماية دقة البيانات</b><p>لا توجد شموع/مؤشرات كافية أو لم يؤكد المحرك اكتمالها. أخفينا درجة الجودة ومستويات الدخول والوقف والأهداف حتى تكتمل البيانات.</p><small>التفاصيل: ' +
        (typeof window.escHtml === 'function' ? window.escHtml(error) : error.replace(/[&<>"]/g, '')) +
        '</small></div>';
      return html.replace(/(<section class="sas-quality-panel[^"]*"[^>]*>)/, '$1' + warning);
    };
  }

  if (typeof originalPrune === 'function') {
    window.pruneUnavailableAnalysis = function (root) {
      originalPrune(root);
      if (!window.__sasQualityDataUnavailable || !root) return;
      root.querySelectorAll('.sas-plan-levels, .mini-levels, #sasTerminalLevels').forEach(node => node.remove());
      root.querySelectorAll('.sas-quality-score-row, .sas-quality-glowbar').forEach(node => node.remove());
      root.querySelectorAll('.sas-terminal-metrics, #sasMovingAverages, .mini-analysis, .recommendation-box').forEach(node => node.remove());
      root.querySelectorAll('.sas-quality-panel').forEach(panel => panel.classList.add('sas-quality-data-incomplete'));
      const tabs = root.querySelector('.sas-terminal-tabs');
      tabs?.querySelectorAll('a[href="#sasTerminalLevels"], a[href="#sasTerminalMetrics"], a[href="#sasMovingAverages"]').forEach(node => node.remove());
    };
  }
})();