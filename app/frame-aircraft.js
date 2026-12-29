// Dual 4K Frame: update the Miami aircraft board without a layout per marker.
(() => {
  if (location.origin + location.pathname !== window.__pitvAircraftURL ||
      window.__pitvAircraft || typeof render !== 'function' || typeof latest !== 'object' ||
      !document.querySelector('script[src="display.js?v=2218"]') || !document.querySelector('#flight-list')) return;
  const original=render, planes=new Map(), rows=new Map();
  const set=(el,value)=>{if(el.textContent!==value)el.textContent=value};
  function trim(cache,seen){
    for(const [id,node] of cache) if(!seen.has(id)){node.remove();cache.delete(id)}
  }
  function update(data){
    const all=data.aircraft;
    const ids=new Set(all.map(a=>a.hex));
    if(!all.length||ids.size!==all.length||all.some(a=>!a.hex)||selectedHex||!Number.isFinite(data.location?.lat)||!Number.isFinite(data.location.lon)){
      planes.clear();rows.clear();return original(data);
    }
    latest=data;
    const map=$('#map'), list=$('#flight-list'), positioned=all.filter(a=>Number.isFinite(a.lat)&&Number.isFinite(a.lon));
    const center={lat:data.location.lat,lon:data.location.lon};
    geoMap.selectedStyle=effectiveMapStyle(data);
    const view=geoMap.render(center,positioned,geoMap.selectedStyle);
    weatherMap.render(view,effectiveWeather(data));
    const width=map.clientWidth,height=map.clientHeight;
    if(!rows.size){
      $$('.plane,.estate-marker,.target-line').forEach(n=>n.remove());
      list.replaceChildren();
      addEstateMarker(view,center);
    }
    const home=view.project(center.lat,center.lon), estate=map.querySelector('.estate-marker');
    estate.style.left=home.x+'px';estate.style.top=home.y+'px';
    const seen=new Set();
    for(const a of positioned){
      const p=view.project(a.lat,a.lon);
      if(p.x<0||p.y<0||p.x>width||p.y>height)continue;
      seen.add(a.hex);
      let marker=planes.get(a.hex);
      const icon=RahaminTrafficMarkers.aircraftIcon(a,view.zoom,width>=950?9:4);
      if(!marker){
        marker=document.createElement('button');marker.type='button';marker.className='plane';
        marker.innerHTML='<span class="plane-icon"></span><span class="plane-label"></span>';
        const choose=e=>{e.stopPropagation();selectTarget(marker.contact)};
        marker.onpointerdown=marker.ontouchstart=choose;
        marker.onclick=e=>e.stopPropagation();
        planes.set(a.hex,marker);map.append(marker);
      }
      marker.contact=a;
      if(marker.icon!==icon){
        marker.firstChild.innerHTML=icon;marker.icon=icon;
        marker.style.setProperty('--traffic-size',marker.querySelector('.traffic-glyph').getAttribute('width')+'px');
      }
      marker.style.left=p.x+'px';marker.style.top=p.y+'px';
      const band=BaiamonteAircraftVisual.apply(marker,a.altitude,a.track);
      const label=a.flight||String(a.hex).toUpperCase();
      marker.title=label+' · '+fmt(a.altitude)+' ft · '+band.label;
      set(marker.lastChild,label);
    }
    trim(planes,seen);
    RahaminTrafficMarkers.compactNearbyMarkers(map.querySelectorAll('.plane'));
    trim(rows,ids);
    const sorted=all.slice().sort((a,b)=>((a.distance_km??Infinity)-(b.distance_km??Infinity))||((a.seen??Infinity)-(b.seen??Infinity)));
    sorted.forEach((a,i)=>{
      let row=rows.get(a.hex);
      const key=[a.flight,a.registration,a.aircraft_type_name,a.aircraft_type,a.operator,a.country_code,a.category_label,a.icao?.country_name].join('|');
      if(!row||row.identity!==key){
        row?.remove();row=flightRow(a);row.identity=key;rows.set(a.hex,row);
      }else{
        set(row.querySelector('strong'),fmt(a.altitude)+' ft');
        const meta=row.querySelectorAll('.flight-meta span');
        set(meta[0],Number.isFinite(a.distance_km)?a.distance_km.toFixed(1)+' km':'Distance unavailable');
        set(meta[1],fmt(a.speed)+' kt');set(meta[2],fmt(a.track)+'°');
      }
      if(list.children[i]!==row)list.insertBefore(row,list.children[i]||null);
    });
    $('#empty').classList.toggle('show',!positioned.length);
    set($('#fleet-count'),String(all.length));
    $('#feed-light').classList.toggle('online',Boolean(data.receiver_online));
    set($('#feed-status'),data.receiver_online?'Local ADS-B live · '+new Date(data.generated_at*1000).toLocaleTimeString([],{hour:'2-digit',minute:'2-digit'}):'Estate receiver starting');
  }
  render=data=>{
    try{update(data)}catch(error){
      console.warn('Using the standard aircraft board renderer',error.name);
      render=original;window.__pitvAircraft='fallback';original(data);
    }
  };
  window.__pitvAircraft='active';
})();
