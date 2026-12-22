"""Dependency-free Excel workbooks with text-safe cells and filterable sheets."""
import io
import zipfile
import xml.etree.ElementTree as ET


main = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'


def _excel_cell(value, ref):
    cell=ET.Element('{http://schemas.openxmlformats.org/spreadsheetml/2006/main}c', {'r':ref, 't':'inlineStr'})
    inline=ET.SubElement(cell, '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}is')
    text=ET.SubElement(inline, '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}t')
    text.set('{http://www.w3.org/XML/1998/namespace}space', 'preserve')
    value = '' if value is None else str(value)
    text.text = ''.join(char for char in value[:32767]
                        if char in '\t\n\r' or 32 <= ord(char) <= 55295 or 57344 <= ord(char) <= 65533 or ord(char) >= 65536)
    return cell

def _excel_number_cell(value, ref):
    cell=ET.Element('{http://schemas.openxmlformats.org/spreadsheetml/2006/main}c', {'r':ref})
    number=ET.SubElement(cell,'{http://schemas.openxmlformats.org/spreadsheetml/2006/main}v')
    number.text=str(int(value or 0))
    return cell

def _column(index):
    name = ''
    while index:
        index, offset = divmod(index - 1, 26)
        name = chr(65 + offset) + name
    return name


def _worksheet(values, widths, numeric):
    sheet=ET.Element('{%s}worksheet'%main)
    views=ET.SubElement(sheet,'{%s}sheetViews'%main); view=ET.SubElement(views,'{%s}sheetView'%main,{'workbookViewId':'0'})
    ET.SubElement(view,'{%s}pane'%main,{'ySplit':'1','topLeftCell':'A2','activePane':'bottomLeft','state':'frozen'})
    cols=ET.SubElement(sheet,'{%s}cols'%main)
    for idx,width in enumerate(widths, 1):
        ET.SubElement(cols,'{%s}col'%main,{'min':str(idx),'max':str(idx),'width':str(width),'customWidth':'1'})
    data=ET.SubElement(sheet,'{%s}sheetData'%main)
    for ri,row in enumerate(values,1):
        line=ET.SubElement(data,'{%s}row'%main,{'r':str(ri)})
        for ci,value in enumerate(row):
            col = _column(ci + 1)
            cell=_excel_number_cell(value,f'{col}{ri}') if ri>1 and ci in numeric else _excel_cell(value,f'{col}{ri}')
            if ri==1:cell.set('s','1')
            line.append(cell)
    lastcol = _column(len(widths))
    lastrow = str(len(values))
    ET.SubElement(sheet,'{%s}autoFilter'%main,{'ref':f'A1:{lastcol}{lastrow}'})
    return sheet


def workbook(specs):
    """Write sheets given (name, rows, column widths, zero-based numeric columns)."""
    main='http://schemas.openxmlformats.org/spreadsheetml/2006/main'
    rel='http://schemas.openxmlformats.org/officeDocument/2006/relationships'
    pkg='http://schemas.openxmlformats.org/package/2006/relationships'
    ct='http://schemas.openxmlformats.org/package/2006/content-types'
    ET.register_namespace('',main); ET.register_namespace('r',rel)
    workbook=ET.Element('{%s}workbook'%main)
    sheets=ET.SubElement(workbook,'{%s}sheets'%main)
    rootrels=ET.Element('{%s}Relationships'%pkg)
    ET.SubElement(rootrels,'{%s}Relationship'%pkg,{'Id':'rId1','Type':rel+'/officeDocument','Target':'xl/workbook.xml'})
    bookrels=ET.Element('{%s}Relationships'%pkg)
    ET.SubElement(bookrels,'{%s}Relationship'%pkg,{'Id':'rIdStyles','Type':rel+'/styles','Target':'styles.xml'})
    styles=ET.Element('{%s}styleSheet'%main)
    fonts=ET.SubElement(styles,'{%s}fonts'%main,{'count':'2'})
    ET.SubElement(fonts,'{%s}font'%main)
    headfont=ET.SubElement(fonts,'{%s}font'%main);ET.SubElement(headfont,'{%s}b'%main)
    color=ET.SubElement(headfont,'{%s}color'%main,{'rgb':'FFFFFFFF'})
    fills=ET.SubElement(styles,'{%s}fills'%main,{'count':'3'})
    ET.SubElement(fills,'{%s}fill'%main).append(ET.Element('{%s}patternFill'%main,{'patternType':'none'}))
    ET.SubElement(fills,'{%s}fill'%main).append(ET.Element('{%s}patternFill'%main,{'patternType':'gray125'}))
    green=ET.SubElement(fills,'{%s}fill'%main);ET.SubElement(green,'{%s}patternFill'%main,{'patternType':'solid'}).append(ET.Element('{%s}fgColor'%main,{'rgb':'FF16834A'}))
    borders=ET.SubElement(styles,'{%s}borders'%main,{'count':'1'});ET.SubElement(borders,'{%s}border'%main)
    bases=ET.SubElement(styles,'{%s}cellStyleXfs'%main,{'count':'1'});ET.SubElement(bases,'{%s}xf'%main,{'numFmtId':'0','fontId':'0','fillId':'0','borderId':'0'})
    xfs=ET.SubElement(styles,'{%s}cellXfs'%main,{'count':'2'})
    ET.SubElement(xfs,'{%s}xf'%main,{'numFmtId':'0','fontId':'0','fillId':'0','borderId':'0','xfId':'0'})
    ET.SubElement(xfs,'{%s}xf'%main,{'numFmtId':'0','fontId':'1','fillId':'2','borderId':'0','xfId':'0','applyFont':'1','applyFill':'1','applyAlignment':'1'}).append(ET.Element('{%s}alignment'%main,{'vertical':'center'}))
    cellstyles=ET.SubElement(styles,'{%s}cellStyles'%main,{'count':'1'});ET.SubElement(cellstyles,'{%s}cellStyle'%main,{'name':'Normal','xfId':'0','builtinId':'0'})
    types=ET.Element('{%s}Types'%ct)
    ET.SubElement(types,'{%s}Default'%ct,{'Extension':'rels','ContentType':'application/vnd.openxmlformats-package.relationships+xml'})
    ET.SubElement(types,'{%s}Default'%ct,{'Extension':'xml','ContentType':'application/xml'})
    ET.SubElement(types,'{%s}Override'%ct,{'PartName':'/xl/workbook.xml','ContentType':'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml'})
    ET.SubElement(types,'{%s}Override'%ct,{'PartName':'/xl/styles.xml','ContentType':'application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml'})
    documents = []
    for index, (name, values, widths, numeric) in enumerate(specs, 1):
        key = str(index)
        identifier = 'rId' + key
        target = f'worksheets/sheet{key}.xml'
        ET.SubElement(sheets, '{%s}sheet' % main, {'name': name, 'sheetId': key, '{%s}id' % rel: identifier})
        ET.SubElement(bookrels, '{%s}Relationship' % pkg, {'Id': identifier, 'Type': rel + '/worksheet', 'Target': target})
        ET.SubElement(types, '{%s}Override' % ct, {'PartName': '/xl/' + target,
            'ContentType': 'application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml'})
        documents.append(('xl/' + target, _worksheet(values, widths, numeric)))
    stream=io.BytesIO()
    with zipfile.ZipFile(stream,'w',zipfile.ZIP_DEFLATED) as book:
        parts = (('[Content_Types].xml',types),('_rels/.rels',rootrels),('xl/workbook.xml',workbook),('xl/_rels/workbook.xml.rels',bookrels),('xl/styles.xml',styles))
        for path, root in (*parts, *documents):
            book.writestr(path,ET.tostring(root,encoding='utf-8',xml_declaration=True))
    stream.seek(0)
    return stream

