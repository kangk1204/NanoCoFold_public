/* Shared inline-string XLSX writer from NanoCoFold Sites. */
(() => {
// Minimal OOXML workbook. Text is always inline text, never an Excel formula.
const encoder = new TextEncoder();
const xml = value => String(value).replace(/_x[0-9a-fA-F]{4}_/g, match => '_x005F_' + match.slice(1))
  .replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\ufffe\uffff]/g, c => '_x' + c.charCodeAt(0).toString(16).toUpperCase().padStart(4,'0') + '_')
  .replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;').replace(/\r/g,'&#13;');
const column = n => { let out=''; for(n++;n;n=Math.floor((n-1)/26))out=String.fromCharCode(65+(n-1)%26)+out;return out; };
const crcTable=Array.from({length:256},(_,n)=>{for(let i=0;i<8;i++)n=n&1?0xedb88320^(n>>>1):n>>>1;return n>>>0;});
function crc(bytes,initial=0xffffffff){let value=initial;for(const byte of bytes)value=crcTable[(value^byte)&255]^(value>>>8);return value>>>0;}
function header(size,values){
  const data=new Uint8Array(size),view=new DataView(data.buffer);
  for(const [offset,value,width]of values){
    if(width===2)view.setUint16(offset,value,true);
    else view.setUint32(offset,value,true);
  }
  return data;
}
async function zip(files,signal){
  const parts=[],central=[];let offset=0;
  for(const [name,strings]of files){
    const path=encoder.encode(name);let size=0,checksum=0xffffffff,index=0;
    const stream=new ReadableStream({pull(controller){
      if(signal?.aborted){controller.error(new DOMException('Aborted','AbortError'));return;}
      if(index===strings.length){controller.close();return;}
      const bytes=encoder.encode(strings[index++]);size+=bytes.length;checksum=crc(bytes,checksum);controller.enqueue(bytes);
    }}).pipeThrough(new CompressionStream('deflate-raw'));
    const reader=stream.getReader(),chunks=[];let compressed=0;
    while(true){const {done,value}=await reader.read();if(done)break;chunks.push(value);compressed+=value.length;}
    checksum=(checksum^0xffffffff)>>>0;
    if(size>0xffffffff||offset+compressed>0xffffffff)throw Error('Excel 파일이 ZIP 한도를 넘습니다. 분석을 나누어 저장하세요.');
    parts.push(header(30,[[0,0x04034b50,4],[4,20,2],[6,0x800,2],[8,8,2],[14,checksum,4],[18,compressed,4],[22,size,4],[26,path.length,2]]),path);
    for(const chunk of chunks)parts.push(chunk);
    central.push(header(46,[[0,0x02014b50,4],[4,20,2],[6,20,2],[8,0x800,2],[10,8,2],[16,checksum,4],[20,compressed,4],[24,size,4],[28,path.length,2],[42,offset,4]]),path);
    offset+=30+path.length+compressed;
  }
  const centralSize=central.reduce((n,b)=>n+b.byteLength,0);
  if(files.length>65535)throw Error('Excel 시트 수가 너무 많습니다. 분석을 나누어 저장하세요.');
  return new Blob([...parts,...central,header(22,[[0,0x06054b50,4],[8,files.length,2],[10,files.length,2],[12,centralSize,4],[16,offset,4]])],{type:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'});
}
class CatalogWorkbook {
  sheets=[];
  addSheet(name,headings){
    const sheet={name,headings,rows:[],count:0};this.sheets.push(sheet);
    const append=values=>{
      if(sheet.count>=1048576)throw Error('Excel 시트의 행 한도를 넘었습니다.');
      const cells=values.map((value,i)=>{
        const ref=column(i)+(sheet.count+1);
        if(value===null||value===undefined)return `<c r="${ref}"/>`;
        if(typeof value==='number')return Number.isFinite(value)?`<c r="${ref}"><v>${value}</v></c>`:`<c r="${ref}"/>`;
        if(typeof value==='boolean')return `<c r="${ref}" t="b"><v>${Number(value)}</v></c>`;
        if(String(value).length>32767)throw Error('Excel 셀의 글자 한도를 넘었습니다. 원본 파일을 확인하세요.');
        return `<c r="${ref}" t="inlineStr"><is><t xml:space="preserve">${xml(value)}</t></is></c>`;
      });
      sheet.rows.push(`<row r="${++sheet.count}">${cells.join('')}</row>`);
    };
    append(headings);return {append,get count(){return sheet.count;}};
  }
  async finish({signal}={}){
    const files=[['[Content_Types].xml',[`<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>${this.sheets.map((_,i)=>`<Override PartName="/xl/worksheets/sheet${i+1}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>`).join('')}</Types>`]],
      ['_rels/.rels',[`<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>`]],
      ['xl/workbook.xml',[`<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>${this.sheets.map((s,i)=>`<sheet name="${xml(s.name)}" sheetId="${i+1}" r:id="rId${i+1}"/>`).join('')}</sheets></workbook>`]],
      ['xl/_rels/workbook.xml.rels',[`<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">${this.sheets.map((_,i)=>`<Relationship Id="rId${i+1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet${i+1}.xml"/>`).join('')}</Relationships>`]]];
    this.sheets.forEach((s,i)=>files.push([`xl/worksheets/sheet${i+1}.xml`,[
      `<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews><cols>${s.headings.map((h,j)=>`<col min="${j+1}" max="${j+1}" width="${/아미노산 서열|Amino acid sequence/.test(h)?62:/이유|reason|URL/.test(h)?48:Math.min(36,Math.max(14,String(h).length+4))}" customWidth="1"/>`).join('')}</cols><sheetData>`,
      ...s.rows,`</sheetData><autoFilter ref="A1:${column(s.headings.length-1)}${s.count}"/></worksheet>`]]));
    return zip(files,signal);
  }
}

globalThis.NanoCoFoldWorkbook=CatalogWorkbook;
})();
