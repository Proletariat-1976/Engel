// Original frontispiece, seeded engraving. Build once, off the study path.
let cached;
export function riverPrint() {
  if (cached) return cached;
  const frame = document.createElement("div");
  frame.innerHTML = `<svg viewBox="0 0 500 365" role="img" aria-label="河岸版画，拱桥横跨水面，两岸有树木与远山">
<defs>
<clipPath id="arch">
<path d="M28 319V204a222 180 0 0 1 444 0v115Z"/>
</clipPath>
<pattern id="shade" width="5" height="5" patternUnits="userSpaceOnUse" patternTransform="rotate(29)">
<path d="M0 0V5" stroke="currentColor" stroke-width="1.7"/>
</pattern>
<pattern id="hatch" width="3" height="3" patternUnits="userSpaceOnUse" patternTransform="rotate(-35)">
<path d="M0 0V3" stroke="currentColor" stroke-width="1.5"/>
</pattern>
</defs>
<g clip-path="url(#arch)">
<circle cx="316" cy="106" r="41" fill="var(--main)" opacity=".87"/>
<g id="sky"/>
<path d="M0 178Q33 145 92 157T194 141Q251 119 299 150T421 126L500 129V223H0" fill="var(--bg)"/>
<path d="M0 178Q33 145 92 157T194 141Q251 119 299 150T421 126L500 129V223H0" fill="url(#shade)" opacity=".56"/>
<path d="M0 154Q76 115 175 166T365 153L504 119V215H0Z" fill="url(#hatch)"/>
<g id="town"/>
<path d="M0 220Q100 194 210 208T500 193V320H0Z" fill="var(--bg)"/>
<g id="water"/>
<g fill="currentColor">
<path d="M102 180Q250 165 431 178V215H403C398 173 345 174 340 215H324C319 169 250 168 245 215H228C223 171 169 171 166 213H102Z"/>
<path d="M102 176Q250 161 431 174" fill="none" stroke="currentColor" stroke-width="2"/>
<path d="M0 180Q118 181 201 225L63 231Q218 234 230 250Q157 249 119 270L0 294ZM500 170L332 222Q492 224 427 242L500 241Z"/>
<path d="M0 261L103 246L47 269L184 264L59 284L0 310ZM500 239Q452 242 384 270L462 268L266 308L475 301L485 320H500Z" fill="url(#hatch)"/>
<path d="M0 303L137 276L94 297L202 292L99 313L273 309L226 333H0ZM500 258L371 289L480 280L310 322H500Z"/>
</g>
<g id="trees"/>
<g id="grass"/>
<g stroke="currentColor" stroke-width="1.6" fill="none">
<path d="M165 83q11 -3 17 5q7 -10 16 -8m-45 22q8 -3 13 4q4 -7 11 -7m40 -39q6 -1 10 4q3 -6 10 -6"/>
</g>
</g>
<path d="M28 319V204a222 180 0 0 1 444 0v115ZM24 325H476" fill="none" stroke="currentColor" stroke-width="1"/>
<text text-anchor="middle" x="250" y="349" font-size="10" fill="currentColor" letter-spacing="4" font-family="Georgia">I　·　THE RIVER BANK</text>
</svg>`;
  const $ = selector => frame.querySelector(selector);
  let n=767,r=()=>((n=48271*n%2147483647)/2147483647),path=(d,t=1,c='currentColor',a=1)=>`<path d="${d}" stroke="${c}" opacity="${a}" fill="none" stroke-width="${t}"/>`,S='',W='',T='',G='',H='';
  for(let j=0;j<155;j++){let x=r()*500,y=r()*165;S+=path(`M${x} ${y}h${8+r()*85}`,.55,'currentColor',.32)}
  for(let j=0;j<600;j++){let x=r()*500,y=206+r()*116;W+=path(`M${x} ${y}h${r()*44}`,.4+r()*1.1,x>287&&x<331?'var(--main)':'currentColor',.45+r()*.47)}
  for(let j=0;j<34;j++){let x=120+r()*380,y=149+r()*34,h=7+r()*17;H+=`<g stroke="currentColor" fill="var(--bg)"><path d="M${x} ${y}l9 -8 10 8v${h}h-19Z"/><path d="M${x+9} ${y-8}l10 8v${h}h-8v${-h}Z" fill="currentColor"/></g>`}
  for(let [x,y,h] of [[438,204,87],[462,205,118],[411,207,63],[135,214,60],[116,214,103],[62,214,130],[89,215,160],[33,214,113],[158,219,45]]){T+=path(`M${x} ${y}v-${h}`,3);
  for(let j=0;j<h*1.1;j++){let pct=r(),a=x+(r()-.5)*h*(.08+.23*Math.sin(pct*3.14)),b=y-h+pct*h*.84;T+=`<ellipse cx="${a}" cy="${b}" rx="${1+r()*5}" ry="${2+r()*7}" fill="currentColor"/>`+path(`M${a} ${b}l-3 9`,.7,'var(--bg)',r()*.7)}}
  for(let j=0;j<300;j++){let x=r()*500; if(x>140&&x<390)continue;let y=319-r()*32;G+=path(`M${x} ${y}l${(r()-.45)*22} -${r()*51}`,r()*1.7)}
  $('#sky').innerHTML=S;
  $('#water').innerHTML=W;
  $('#trees').innerHTML=T;
  $('#grass').innerHTML=G;
  $('#town').innerHTML=H;
  cached = frame.innerHTML;
  return cached;
}
