async function loadRemoteSchedule() {
  try {
    const res = await fetch(`./schedule.json?t=${Date.now()}`);
    if (!res.ok) return;
    const remote = await res.json();
    if (Array.isArray(remote.events) && remote.events.length > 0) {
      // 更新行程陣列並重新渲染畫面（同時可把 remote.thread_url 顯示成最新連登帖按鈕）
      renderAll(remote);
    }
  } catch (err) {
    console.warn('暫無遠端 schedule.json，使用內建行程。');
  }
}