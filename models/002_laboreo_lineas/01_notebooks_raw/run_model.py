#Basic libraries
import numpy as np
import pandas as pd

# Image Manipulation Libraries #
import os, sys, datetime, time, shutil
import cv2
from subprocess import Popen, PIPE, STDOUT

from flask_mysqldb import MySQL

from shapely.geometry import mapping, shape, MultiPolygon, Polygon, Point, LinearRing, LineString, MultiLineString
import shapely, shapely.geometry
import shapely.wkt
import shapely.affinity
#from shapely.validation import make_valid

from collections import defaultdict

import fiona
from fiona.crs import from_epsg
import rasterio
import rasterio.mask

from skimage.draw import ellipse
from skimage.measure import find_contours, approximate_polygon, subdivide_polygon
from skimage.morphology import skeletonize_3d
from skimage.transform import hough_line, hough_line_peaks

import csv

import math

from PIL import Image, ImageFilter, ImageEnhance, ImageOps, ImageChops

# GDAL Libraries #
from osgeo import gdal
from osgeo import gdal_array
from osgeo import osr
from osgeo import ogr
import osr

from sklearn.metrics import jaccard_similarity_score

# Keras Libraries #
from keras.models import Sequential
from keras.models import Model,load_model
from keras.models import model_from_json
from keras.layers import Input, concatenate, merge, Conv2D, Cropping2D, Convolution2D, MaxPooling2D, UpSampling2D, Reshape, core, Dropout, ZeroPadding2D, Activation
from keras.optimizers import Adam, SGD, RMSprop
from keras.callbacks import ModelCheckpoint, LearningRateScheduler
from keras import backend as K

#Zonal stats
from rasterstats import zonal_stats
import geopandas as gpd

#Convert data to Geojson
import json

#Zip File
import zipfile
import psycopg2

##Geoserver for displaying images
from geoserver.catalog import Catalog
from geoserver.util import shapefile_and_friends as gushape
cat = Catalog("http://localhost:8080/geoserver/rest", "admin", "Oje38162")

#Run multiple CPUs
import theano
theano.config.openmp = True
limite = sys.maxsize

sys.setrecursionlimit(10000)
print("array limit", limite)

#DB config
import MySQLdb
db = MySQLdb.connect(host="localhost",    # your host, usually localhost
                     user="root",         # your username
                     passwd="Oje38162",  # your password
                     db="myflaskapp",
                     cursorclass=MySQLdb.cursors.DictCursor)        # name of the data base
cur = db.cursor()


# Basic Folder DATA ####################################################################################################################################
#Image data
root_folder = os.path.abspath("")
imagepathpath = "/var/www/myflaskapp/userimages/" + str(username)
basepath = "/var/www/myflaskapp/userimages/" + str(username) + "/process_server/" + str(process_id)
temppath = "/var/www/myflaskapp/userimages/" + str(username) + "/process_server/" + str(process_id) + '/tmp'
shapepath = "/var/www/myflaskapp/userimages/" + str(username) + '/shapefiles'

datadir = os.path.abspath(basepath)

baseimage = 'TIF'
codimage = '{}.'+ baseimage
modelo = 'modelo'
predimages = "run_mod" + model_id + "_image" + ".csv"
predvectores = "run_mod" + model_id + "_vector" + ".csv"

#Add task_id to table
ts = time.time()
st = datetime.datetime.fromtimestamp(ts).strftime('%Y-%m-%d %H:%M:%S')
cur.execute("UPDATE process_server SET process_start =%s WHERE id=%s",(st, process_id))
db.commit()

#Function to update table
def updatemessage(service, message, statuscode):
    table = 'process_server'
    if (service == 1):
        table = 'process_service'

    ts = time.time()
    st = datetime.datetime.fromtimestamp(ts).strftime('%Y-%m-%d %H:%M:%S')
    cur.execute("UPDATE "+ table + " SET message = %s, last_update =%s, status_code =%s WHERE id=%s",(message, st, statuscode, process_id))
    db.commit()
    return


###################################################################################
## Predict output for target Image


# Check if Shapefile is setup..or process full raster
#Load the Vector CSV file in search of sh
def check_shapefile():
    shapefilepath, shape_epsg, shape_set_up, idvector, vectorID = '', 0, 0, 0, ''
    file_path = os.path.abspath(datadir + '/' + predvectores)
    if (os.path.exists(file_path)):
        GS = pd.read_csv(file_path, names=['Id', 'VectorID'], skiprows=1)
        FS = pd.DataFrame(GS)
        count = 1
        first = 0

        #Loop target images
        for vectortarget in FS.iterrows():
            idvector = vectortarget[1][0]
            vectorID = vectortarget[1][1]
            #search for zip path
            zippath = os.path.abspath(shapepath + '/' + vectorID + '.zip')

            #unzip file in temp dir
            zip_ref = zipfile.ZipFile(zippath, 'r')
            zip_ref.extractall(temppath)
            zip_ref.close()

            #Get zipfile name
            shapefilepath = os.path.abspath(temppath)
            filelist = [ f for f in os.listdir(shapefilepath) if f.endswith(".shp") ]
            for f in filelist:
                zipfilename = f

            #Get Layer CRS
            shapefilepath = os.path.abspath(temppath + '/' + zipfilename)
            print ("  shape path: " + shapefilepath)
            infile = ogr.Open(shapefilepath)
            layer = infile.GetLayer()
            spatialRef = layer.GetSpatialRef()
            shape_epsg = spatialRef.GetAttrValue("AUTHORITY", 1)
            del infile
            del layer

            shape_set_up = 1

    return shapefilepath, shape_epsg, shape_set_up, idvector, vectorID

def rasterioclip(input_tiff_path, input_shape_path, image_name, shape_epsg):
    
    #Open shapefile
    with fiona.open(input_shape_path, "r") as shapefile:
        features = [feature["geometry"] for feature in shapefile]
        # https://sgillies.net/2011/12/21/fiona-and-shapely-spatially-cleaning-features.html

    #Open Tiff file & Mask file
    with rasterio.open(input_tiff_path) as src:
        epsg = src.crs
        projection = str(epsg).split(":")[1]
        numerofbands = src.count

        if (projection != shape_epsg): 
            message = 'Error: Shape and Image EPSG do not match. Reproject and restart.'
            statuscode = 5
            updatemessage(0, message, statuscode)
            quit()
        else:
            out_image, out_transform = rasterio.mask.mask(src, features, crop=True, pad=True,all_touched=True,nodata=135)
            out_meta = src.meta.copy()

    out_meta.update({"driver": "GTiff",
                 "height": out_image.shape[1],
                 "width": out_image.shape[2],
                 "transform": out_transform},
                 compress='lzw',
                 bigtiff="IF_NEEDED")

    del out_transform
    del src
    
    #SAve file
    dest_file_path = os.path.join(temppath, image_name + ".tif")
    #dest_file_path = os.path.join(basepath, image_name + ".tif")

    with rasterio.open(dest_file_path, "w", **out_meta) as dest:
        dest.write(out_image)

    del out_image
    del dest

    return dest_file_path, numerofbands

def clip_image(input_tiff_path, input_shape_path, image_name, shape_epsg):
    dest_file_path = os.path.join(temppath, image_name)
    print ("  dest file: " + dest_file_path)

    # Open datasets
    cube = gdal.Open(input_tiff_path, gdal.GA_ReadOnly)
    projection = cube.GetProjectionRef()

    projInfo = cube.GetProjection()
    spatialRef = osr.SpatialReference()
    spatialRef.ImportFromWkt(projInfo)
    projection = spatialRef.GetAttrValue('AUTHORITY', 1)
    outputSRS = 'EPSG:' + str(projection)

    print ("  Image Projection: ", projection, " / Shape Projection: ", shape_epsg)
    del cube

    if (projection != shape_epsg): 
        message = 'Error: Shape and Image EPSG do not match. Reproject and restart.'
        updatemessage(0, message, 5)
        quit()

    #OutTile = gdal.Warp(dest_file_path, input_tiff_path, format='GTiff', 
    #    dstSRS=outputSRS, cutlineDSName=input_shape_path, cropToCutline=True, dstNodata=100,
    #    creationOptions = ['BLOCKXSIZE=512', 'BLOCKYSIZE=512','BIGTIFF=YES', 'TILED=yes','COMPRESS=LZW'])

    c = fiona.open(input_shape_path)
    minx, miny, maxx, maxy = c.bounds

    OutTile = gdal.Warp(dest_file_path, input_tiff_path, format='GTiff', 
        dstSRS=outputSRS, outputBounds=[minx, miny, maxx, maxy],
        creationOptions = ['BLOCKXSIZE=512', 'BLOCKYSIZE=512','BIGTIFF=YES', 'TILED=yes','COMPRESS=LZW'])

    print("  Done clipping image")
    del OutTile

    return dest_file_path


def jaccard_coef(y_true, y_pred):
    smooth = 1e-12
    # __author__ = Vladimir Iglovikov
    intersection = K.sum(y_true * y_pred, axis=[0, -1, -2])
    sum_ = K.sum(y_true + y_pred, axis=[0, -1, -2])

    jac = (intersection + smooth) / (sum_ - intersection + smooth)

    return K.mean(jac)


def jaccard_coef_int(y_true, y_pred):
    smooth = 1e-12
    # __author__ = Vladimir Iglovikov
    y_pred_pos = K.round(K.clip(y_pred, 0, 1))

    intersection = K.sum(y_true * y_pred_pos, axis=[0, -1, -2])
    sum_ = K.sum(y_true + y_pred, axis=[0, -1, -2])
    jac = (intersection + smooth) / (sum_ - intersection + smooth)
    return K.mean(jac)

def loadmodel():
    model_path = os.path.abspath("model/" + model_id + "/model.h5")
    model = load_model(str(model_path), custom_objects={'jaccard_coef': jaccard_coef, 'jaccard_coef_int': jaccard_coef_int})
    return model


def loadarray(inputname):
    numpy_folder = os.path.abspath("model/" + model_id + "/")
    train_input_file = numpy_folder + '/' + inputname + ".npy"
    train_x_data = np.load(train_input_file)
    return train_x_data

def read_and_normalize_train_data(train_data, norm_mean, norm_std):
    #open array data
    train_data = ((train_data[:,:,:] - norm_mean)/norm_std).astype(np.float32)
    return train_data


def loadimage(path):
    print("Process 1 - Load image: ", IMagenID)
    
    #If shape_set_up = 1 clip the raster and update path
    shape_set_up = 0
    shapefilepath = ''
    shapefilepath, shape_epsg, shape_set_up, idvector, vectorID = check_shapefile()

    imagearea = cur.execute("""SELECT * FROM myimages WHERE owner = %s AND image= %s""", [str(username), IMagenID])                              
    process_img_aoi = cur.fetchall()
    im_area_has = 0
    if imagearea > 0:
        for row in process_img_aoi:
            im_area_has = row['im_area_has']
            im_id = row['id']

    area = 0
    if (shape_set_up == 1):
        #check shapefile validity & fix if needed 

        #if (projection != shape_epsg): 
        #    message = 'Error: Shape and Image EPSG do not match. Reproject and restart.'
        #    updatemessage(0, message, 5)
        #    quit()

        #Get shapefile area
        result = cur.execute("""SELECT * FROM myvectors WHERE id = %s""", [idvector])                              
        process_aoi = cur.fetchall()
        if result > 0:
            for row in process_aoi:
                area = row['area_has']
        
        print("AOI Area ", area, " - task id: ", idvector)

        #Check Shapefile validity 

        #Gdal Clip image / shapefile
        path  = clip_image(path, shapefilepath, IMagenID, shape_epsg)
        cube = gdal.Open(path)
        numerofbands = int(cube.RasterCount)
           
    if (shape_set_up != 1):
            #Load bands
            cube = gdal.Open(path)
            numerofbands = int(cube.RasterCount)
    
    #update shapefile on process
    cur.execute("UPDATE process_server SET shape_id = %s, shape = %s, aoi_has = %s, aoi_img_has = %s WHERE task_id=%s",(idvector, vectorID, area, im_area_has, task_id))
    db.commit()
    
    #update image status
    status = 0
    cur.execute("UPDATE myimages SET status = %s WHERE id=%s and owner=%s",(status, im_id, str(username)))
    db.commit()
    
    #get EPSG
    projInfo = cube.GetProjection()
    spatialRef = osr.SpatialReference()
    spatialRef.ImportFromWkt(projInfo)
    epsg = spatialRef.GetAttrValue('AUTHORITY', 1)

    bands = []
    for i in range(1, 4):
        bnd1 = cube.GetRasterBand(i)
        img1 = bnd1.ReadAsArray(0,0,cube.RasterXSize, cube.RasterYSize)
        del bnd1
        bands.append(np.array(img1))
        del img1
    bands = np.asarray(bands)
    img = np.dstack(bands)
    im_size = bands[0].shape[:2]
    del bands 

    #Get image corners...with GDAL and close dataset
    ulx, xres, xskew, uly, yskew, yres  = cube.GetGeoTransform()

    #get pizel size
    pixelSizeX = xres
    pixelSizeY =-yres

    lrx = ulx + (cube.RasterXSize * xres)
    lry = uly + (cube.RasterYSize * yres)

    xfull_max = float(lrx)
    xfull_min = float(ulx)
    yfull_max = float(uly)
    yfull_min = float(lry)

    del cube
    
    print("    XMax", xfull_max, "XMin", xfull_min, "YMax", yfull_max, "YMin", yfull_min)
    print("   Input image size: ", im_size)
    print("  Process 1 - Loading Image - DONE")
    
    #delete temp image 
    #if (shape_set_up == 1):
    #    os.remove(path)

    return img, im_size, xfull_max, xfull_min, yfull_max, yfull_min, epsg, shapefilepath, shape_set_up, pixelSizeX, pixelSizeY
    

def get_scalers(im_size, xfull_max, xfull_min, yfull_max, yfull_min):
    h, w = im_size
    w_ = 1 * w * w / (w + 1)
    h_ = 1 * h * h / (h + 1)
    wi_max = abs(xfull_max - xfull_min)
    he_max = abs(yfull_max - yfull_min)
    return w_ / wi_max, h_ / he_max, w, h

def pred_image(vary, varx, h, w, img, bands_out):
    print("   Process 2 - Generate Prediction: ", IMagenID)

    celda = 256
    inputbands = 3

    lastrow = int(h - vary)+celda
    lastcol = int(w - varx)+celda
    print("Last Row ", lastrow/vary)
    print("Last Col ", lastcol/varx)

    targetimage = []
    outputimage = []
    minx = 0

    a = 0
    b = lastcol
    c = 0
    d = lastrow

    #generate padding borders
    datatype = img.dtype
    print ( "Datatype: ", datatype)
    zeroarray = np.zeros((h+celda, w+celda, inputbands),dtype=datatype)
    zeroarray[:h,:w,:inputbands] = img[:,:,:inputbands]
    del img
    
    #Generate prediction image
    prediction = np.zeros((h+celda, w+celda, bands_out),dtype=datatype)
    #prediction = np.zeros((h+celda, w+celda, bands_out))

    minx = a
    norm_mean = loadarray('normdata_meanarray')
    norm_std = loadarray('normdata_stdarray')

    for i in range(a,b,varx):
            maxx = int(i + varx)
            miny = c
            for j in range(c, d, vary):
                maxy = int(miny + vary)
                if(minx <= lastcol and miny <= lastrow):
                    imagetarget = zeroarray[miny:maxy, minx:maxx]
                    
                    #read and normal.
                    imagetarget = read_and_normalize_train_data(imagetarget,norm_mean,norm_std)
                    x, y, z = imagetarget.shape
                    imagetarget = np.reshape(imagetarget, (1, x, y, z))
                    out_data = 255 * model.predict(imagetarget, batch_size=1, verbose=0)
                    prediction[miny:maxy, minx:maxx,:] = np.reshape(out_data, [vary, varx, bands_out])

                    del imagetarget
                    del out_data

                miny += vary
            minx += varx

    print("   Process 2 - Prediction DONE")    
    return prediction


######################################################################################################
#Process image for better results. Enhace image and SAVE Results

def savetiff(src, prediction, xfull_min,yfull_min,xfull_max,yfull_max, h, w, IMagenID, clases):

    #Define image size & data
    bandsout = 1
    xmin,ymin,xmax,ymax = [xfull_min,yfull_min,xfull_max,yfull_max]
    
    nrows = h
    ncols = w

    xres = (xmax-xmin)/float(ncols)
    yres = (ymax-ymin)/float(nrows)
    geotransform=(xmin,xres,0,ymax,0, -yres)   


    IMagenID = IMagenID.rsplit('.', 1)[0]
    name = os.path.abspath(temppath + "/" + str(IMagenID) + "_p" + str(process_id) + "_v0.tif")
    output_raster = gdal.GetDriverByName('GTiff').Create(name ,ncols, nrows, bandsout, gdal.GDT_Byte,options=['BIGTIFF=YES', 'TILED=yes','COMPRESS=LZW'])  # Open the file
    output_raster.SetGeoTransform(geotransform)  
    srs = osr.SpatialReference()                 
    srs.ImportFromEPSG(src)                     
    output_raster.SetProjection( srs.ExportToWkt() )   

    # Select faults lines band 1
    output_raster.GetRasterBand(1).WriteArray(prediction[:h,:w,0])

    del output_raster


#Lets try to read the grid file and get all the images names #################################################################

#Load model and weights
#Update Table
# sourcery skip: hoist-statement-from-loop
message = '   Process started (1/3): Loading image & prediction'
updatemessage(0, message, 2)

model = loadmodel()

#Load the target images for phase1 
path = os.path.abspath(datadir + '/' + predimages)
GS = pd.read_csv(path, names=['Id', 'ImageId'], skiprows=1)
FS = pd.DataFrame(GS)
count = 1
first = 0

#Loop target images
for imagetarget in FS.iterrows():
    idimage = imagetarget[1][0]
    IMagenID = imagetarget[1][1]
    print("Load data from: ", IMagenID, "Id: ", idimage)
    print("Image: ", count, " from ", len(FS))

    path = os.path.abspath(imagepathpath + '/' + IMagenID)
    img, im_size, xfull_max, xfull_min, yfull_max, yfull_min, epsg, shapefilepath, shape_set_up, pixelSizeX, pixelSizeY = loadimage(path)
    x_scaler, y_scaler, w, h = get_scalers(im_size, xfull_max, xfull_min, yfull_max, yfull_min)
    
    vary = 256
    varx = 256
    clases = 1
    src = int(epsg)
    project_epsg = epsg
    print("  Project EPSG: ", project_epsg, "Pixel_X_size: ", pixelSizeX, "Pixel_Y_size: ", pixelSizeY)

    prediction = pred_image(vary, varx, h, w, img, clases)
    del img

    savetiff(src, prediction, xfull_min,yfull_min,xfull_max,yfull_max, h, w, IMagenID, clases) 
    del prediction

    count = count + 1            
    print("-------------------------------------------------------------------------------------")

#Update Table
print(" ## Finish prediction Phase 3/3##") 

message = 'Process started (Final): Improving Results'
updatemessage(0, message, 3)


#######################################################################################################
#######################################################################################################
#Phase2
#Carga imagen Base
#Carga imagen Base
def loadimagefase2(IMagenID):
    print("  Process 1 - Load Lines image: ", IMagenID)
    #Load bands
    IMagenID = IMagenID.rsplit('.', 1)[0]
    name = os.path.abspath(temppath + "/" + str(IMagenID) + "_p" + str(process_id) + "_v0.tif")
    
    cube = gdal.Open(name)
    bnd1 = cube.GetRasterBand(1)
    img1 = bnd1.ReadAsArray(0,0,cube.RasterXSize, cube.RasterYSize)
    del bnd1

    #Stack an image to 3 bands/display
    img = np.array(img1, np.uint8)
    im_size = img.shape[:2]
    del img1
    
    #Other way to get image corners...with GDAL

    ulx, xres, xskew, uly, yskew, yres  = cube.GetGeoTransform()
    lrx = ulx + (cube.RasterXSize * xres)
    lry = uly + (cube.RasterYSize * yres)
    del cube
    
    xfull_max = float(lrx)
    xfull_min = float(ulx)
    yfull_max = float(uly)
    yfull_min = float(lry)

    print("  XMax", xfull_max, "XMin", xfull_min, "YMax", yfull_max, "YMin", yfull_min)
    print("  Input image size: ", im_size)
    
    return img, im_size, xfull_max, xfull_min, yfull_max, yfull_min
    

def savetiff2(src, prediction, xfull_min,yfull_min,xfull_max,yfull_max, h, w, IMagenID, clases, process_id):

    #Define image size & data
    bandsout = 1
    xmin,ymin,xmax,ymax = [xfull_min,yfull_min,xfull_max,yfull_max]
    
    nrows = h
    ncols = w

    xres = (xmax-xmin)/float(ncols)
    yres = (ymax-ymin)/float(nrows)
    geotransform=(xmin,xres,0,ymax,0, -yres)   


    IMagenID = IMagenID.rsplit('.', 1)[0]
    name = os.path.abspath(basepath + "/download/" + str(IMagenID) + "_p" + str(process_id) + "_lines.tif")
    output_raster = gdal.GetDriverByName('GTiff').Create(name ,ncols, nrows, bandsout, gdal.GDT_Byte,options=['COMPRESS=JPEG'])  # Open the file
    output_raster.SetGeoTransform(geotransform)  
    srs = osr.SpatialReference()                 
    srs.ImportFromEPSG(src)                     
    output_raster.SetProjection( srs.ExportToWkt() )   

    # Select faults lines band 1
    output_raster.GetRasterBand(1).WriteArray(prediction[:h,:w]) 

    del output_raster

    return name


def findlines(img_clip):
    ret,image = cv2.threshold(img_clip,230,255,cv2.THRESH_BINARY)
    
    tested_angles = np.linspace(-np.pi / 2, np.pi / 2, 360)
    h, theta, d = hough_line(image, theta=tested_angles)

    origin = np.array((0, image.shape[1]))
    lines = []
    
    # No limits in borders
    lim0 = origin[0]
    lim1 = origin[1]
    
    out = hough_line_peaks(h, theta, d, min_distance=15, min_angle=10, threshold=None, num_peaks=15)
    out = np.asarray(out)
    #print("data" , np.asarray(out).shape)

    #Loop to detect angle model
    ang = []
    for i in range(0, out.shape[1]):
        _, angle, dist = out[:,i]
        angulo = angle * 180 / (np.pi)
        ang.append(abs(angulo))
    
    averageAng = np.mean(ang)

    for i in range(0, out.shape[1]):
        _, angle, dist = out[:,i]
        angulo = angle * 180 / (np.pi)

        if(averageAng < -45 or averageAng > 45):
            if(angulo < -45 or angulo > 45):
                            
                y0, y1 = (dist - origin * np.cos(angle)) / np.sin(angle)
                
                x = (origin[1] + origin[0])/2
                y = (y1 + y0)/2
                        
                #value to filter border
                border = 0
                if(y > lim0 and y < lim1 ): border = 1
                
                line = ([origin[0], y0], [origin[1], y1], (x,y), border, averageAng)
                lines.append(line)

        if(averageAng < 45 and averageAng >-45):
            if(angulo < 45 and angulo >-45):
                angle = angle - (np.pi/2)
                x0, x1 = (dist - origin * np.cos(angle)) / np.sin(angle)
                
                y = (origin[1] + origin[0])/2
                x = (x1 + x0)/2
                
                #print("Vertical: ", x0, x1, x, y)

                #value to filter border
                border = 0
                if(-x > lim0 and -x < lim1 ): border = 1
                
                line = ([x0, origin[0]], [x1, origin[1]], (x,y), border,averageAng)
                lines.append(line)
        
    return lines

def distance_to_line(self, p1, p2):
        x_diff = p2[0] - p1[0]
        y_diff = p2[1] - p1[1]
        num = abs(y_diff*self[0] - x_diff*self[1] + p2[0]*p1[1] - p2[1]*p1[0])
        den = math.sqrt(y_diff**2 + x_diff**2)

        #print("Self: ", self, "p1: ", p1, "p2: ", p2, "Dist: ", num, den, num / den)
        return num / den


def runlines(img, im_size, cellsize):
    ycells = int(im_size[0]/cellsize)
    xcells = int(im_size[1]/cellsize)
    points = []
    for i in range(0,ycells):
        for j in range(0, xcells):
            img_clip = img[i*cellsize:(i+1)*cellsize,j*cellsize:(j+1)*cellsize]
            #print("Img clip max: ", np.amax(img_clip))
            lines = findlines(img_clip)
            #If number of lines in cell is greater than 1 then process
            if(len(lines)>1):
                #print("  Number of lines ", len(lines))
                #print("  Image details ", i*cellsize,(i+1)*cellsize,j*cellsize,(j+1)*cellsize)
                
                #Get outliers:
                x_out = 0
                y_out = 0
                for line in lines:
                    p00, p01, point, border1, avg0 = line
                    x1, y1 = point
                    
                    #print(x1,y1, x_out, y_out)
                    if(abs(x1) > abs(x_out)): x_out = x1
                    if(y1 > y_out): y_out = y1
                    
                #print("  Outlier: ", x_out, y_out)
                
                for line0 in lines:
                    p00, p01, point, border1, avg1 = line0
                    x1, y1 = point
                    
                    #Avoid outlier
                    #if (x_out==x1 and y_out==y1): print("  dont calculate")
                            
                    if not(x_out==x1 and y_out==y1):
                        
                        #Save both distances
                        result = []

                        for line1 in lines:
                            p10, p11, point2, border2, avg2 = line1
                            
                            if not (p00 == p10):
                                
                                #Calculo trnasecta
                                x2_tar, y2_tar = point2

                                #verify only one direction distance:
                                if(avg1<45):
                                    x1 = abs(x1)
                                    x2_tar = abs(x2_tar)

                                if(x2_tar<x1 or y2_tar>y1):
                                    p1 = np.array(p10)
                                    p2 = np.array(p11)
                                    p3 = np.array(point)
                                    
                                    #only save if not border
                                    if(border1>0):
                                        result0 = distance_to_line(p3,p1, p2)
                                        result.append(result0)

                        result = np.array(result)
                        #print("Result: ", result)

                        result = np.sort(result)
                        #print("Result Sort: ", result)
                        #print(result)

                        y = point[1]+i*cellsize
                        x = abs(point[0])+j*cellsize

                        if(len(result)>=1):
                            result0 = result[0]
                            #result1 = result[1]
                            #average = (result0 + result1)/2

                            #point = (x, y, result0)
                            point = (x, y, float(round((result0/10), 2)))
                            #print("  Results: ", x, y, result0/10)

                            #Filter specific range values for distance. Distance between 2.5mts and 5mts
                            points.append(point)
                            
        print("  -- Process ", i+1, " de ", ycells)
    return points


def scalepoint(points, x_scaler, y_scaler, w, h, sizescaler):
    datafull = []
    print("Number of points: ", len(points))
    for i in range(len(points)):
        data = []
        ycoord1 = -(points[i][1] - float(h)) 

        ycoord2 = float(ycoord1 / (y_scaler))  
        xcoord1 = float(points[i][0] /  (x_scaler)) 

        ycoord3 = abs(ycoord2 + float(yfull_min))
        xcoord2 = abs(xcoord1 + float(xfull_min))

        scaledpoint = points[i][2] * sizescaler

        datafull.append((xcoord2, ycoord3, scaledpoint))
        
    return datafull

def rodales_stats(datain):
    p_25, p_975, p_min, p_max, p_std, p_mean = 0,0,0,0,0,0
    if(len(datain>0)):
        p_min = np.amin(datain)
        p_max = np.amax(datain)
        p_std = np.std(datain)
        p_mean = np.mean(datain)
    return p_min, p_max, p_std, p_mean
    
def intersectshapes(aoishape, pointshape):
    print("Start intersection")
    aoi = gpd.read_file(aoishape)
    point = pointshape
    
    #filter 2.5 and 97.5
    print("Filtering values..")
    data=[]
    for index2, ref in point.iterrows():
        dist=ref['dist']
        data.append(dist)
    data = np.array(data)
    p_25 = np.percentile(data, 2.5)
    p_975 = np.percentile(data, 97.5)
    p_dest = np.std(data)
    point = point[point.dist > p_25]
    point = point[point.dist < p_975]
    print("Finished filtering values: ", p_25, p_975, p_dest)

    data = []
    aoirodal=[]
    data_dist_full=[]
    #calculate intersections
    if('CD_USO_SOL' in aoi.columns and 'dist' in point.columns):
        for index, orig in aoi.iterrows():
            cd_uso=orig['CD_USO_SOL']
            cd_sfg=orig['CD_SGF']
            rodal=orig['RODAL']
            ge_abrev = 'na'
            data_dist=[]
            for index2, ref in point.iterrows():      
                if ref['geometry'].intersects(orig['geometry']): 
                    dist=ref['dist']
                    data_dist.append(dist)
                    data_dist_full.append(dist)

                    if('GE_ABREV' in aoi.columns):
                        ge_abrev = orig['GE_ABREV']
                        data.append({'geometry':ref['geometry'].intersection(orig['geometry']),'CD_USO_SOLO':cd_uso,'GE_ABREV':ge_abrev,'dist':dist})
                    else:
                        data.append({'geometry':ref['geometry'].intersection(orig['geometry']), 'CD_USO_SOLO':cd_uso,'GE_ABREV':ge_abrev,'dist':dist})


            data_dist = np.array(data_dist)
            p_min, p_max, p_std, p_mean = rodales_stats(data_dist)
            print("CD_USO_SOLO: ", cd_uso, p_mean, p_std, p_min, p_max)
            aoirodal.append({'geometry':orig['geometry'],'RODAL':rodal, 'CD_SGF':cd_sfg, 'CD_USO_SOLO':cd_uso,'GE_ABREV':ge_abrev,'Dist_media':p_mean,'Desv_estan':p_std,'Dist_max':p_max,'Dist_min':p_min})
        
        data_dist = np.array(data_dist_full)
        p_min_full, p_max_full, p_std_full, p_mean_full = rodales_stats(data_dist)
        print("Rodal FUll: ", p_min_full, p_max_full, p_std_full, p_mean_full)

    else:
        for index, orig in aoi.iterrows():
            rodal=orig['ID']
            cd_sfg=orig['na']
            ge_abrev = 'na'
            rodal = 'na'
            data_dist=[]
            for index2, ref in point.iterrows():      
                if ref['geometry'].intersects(orig['geometry']): 
                    dist=ref['dist']
                    data_dist.append(dist)
                    data_dist_full.append(dist)
                    #data.append({'geometry':ref['geometry'].intersection(orig['geometry']),'CD_USO_SOLO':rodal,'dist':dist})
                    
                    if('GE_ABREV' in aoi.columns):
                        ge_abrev = orig['GE_ABREV']
                        data.append({'geometry':ref['geometry'].intersection(orig['geometry']),'CD_USO_SOLO':rodal,'GE_ABREV':ge_abrev,'dist':dist})
                    else:
                        data.append({'geometry':ref['geometry'].intersection(orig['geometry']),'CD_USO_SOLO':rodal,'GE_ABREV':ge_abrev,'dist':dist})


            data_dist = np.array(data_dist)
            p_min, p_max, p_std, p_mean = rodales_stats(data_dist)
            print("Rodal: ", rodal, p_mean, p_std, p_min, p_max)
            aoirodal.append({'geometry':orig['geometry'],'RODAL':rodal,'CD_SGF':cd_sfg, 'CD_USO_SOLO':rodal,'GE_ABREV':ge_abrev,'Dist_media':p_mean,'Desv_estan':p_std,'Dist_max':p_max,'Dist_min':p_min})
        
        data_dist = np.array(data_dist_full)
        p_min_full, p_max_full, p_std_full, p_mean_full = rodales_stats(data_dist)
        print("Rodal FUll: ", p_min_full, p_max_full, p_std_full, p_mean_full)
        
    print("Finished intersection")
    return data, aoirodal


def createshapefile(datafull, project_epsg, shapepath, shape_name, aoishape):
    # Create an empty geopandas GeoDataFrame
    newdata = gpd.GeoDataFrame()

    # Coordinates of the Helsinki Senate square in Decimal Degrees
    coordinates = np.array(datafull)
    print(coordinates.shape)

    # Create a Shapely polygon from the coordinate-tuple list
    df_out = pd.DataFrame(columns = ['geometry', 'dist' ])

    for i in range(len(coordinates)):
        
        #Only save if dist makes sense  
        if (coordinates[i][2] < 7):
            if (coordinates[i][2] > 1.8): 
        
                poly = Point((coordinates[i][0],coordinates[i][1]))

                # Create a DataFrame to hold record
                data = {'geometry': [poly],'dist': coordinates[i][2] }

                df_line = pd.DataFrame(data, columns = ['geometry','dist'])
                df_out = pd.concat([df_out, df_line])
        
    newdata = gpd.GeoDataFrame(df_out, geometry='geometry')

    #Clip shapefile
    if (shape_set_up == 1):
        print("Start clipping: ", aoishape)
        data, rodal = intersectshapes(aoishape, newdata)

        #get point data
        data = pd.DataFrame(data, columns = ['geometry','CD_USO_SOLO', 'GE_ABREV', 'dist'])
        newdata = gpd.GeoDataFrame(data,columns=['geometry','CD_USO_SOLO', 'GE_ABREV', 'dist'])

        #get rodal data
        rodal = pd.DataFrame(rodal, columns = ['geometry','RODAL', 'CD_SGF', 'CD_USO_SOLO', 'GE_ABREV', 'Dist_media', 'Desv_estan','Dist_max','Dist_min'])
        rodal = gpd.GeoDataFrame(rodal,columns=['geometry','RODAL', 'CD_SGF', 'CD_USO_SOLO', 'GE_ABREV', 'Dist_media', 'Desv_estan','Dist_max','Dist_min'])
        
        rodal.crs = from_epsg(project_epsg)
        outfp_0 = shapepath + "/aoi_" + shape_name
        rodal.to_file(outfp_0)

        print("  Done cliping AOI shapefile")
    
    # Import specific function 'from_epsg' from fiona module
    newdata.crs = from_epsg(project_epsg)
    print(newdata.crs)

    # Determine the output path for the Shapefile
    outfp = shapepath + "/" + shape_name
    print(outfp)

    # Write the data into that Shapefile and rodal
    newdata.to_file(outfp)

    return outfp, outfp_0



def zip(src, dst,IMagenID):
    zf = zipfile.ZipFile("%s.zip" % (dst), "w", zipfile.ZIP_DEFLATED)
    abs_src = os.path.abspath(src)
    for dirname, subdirs, files in os.walk(src):
        filenamefilter = IMagenID
        for filename in files:
            loopfile = filename.rsplit('.', 1)[0]
            if(filenamefilter == loopfile):
                absname = os.path.abspath(os.path.join(dirname, filename))
                arcname = absname[len(abs_src) + 1:]
                zf.write(absname, arcname)
    zf.close()




#Load the target images/data from CV file
path = os.path.abspath(datadir + '/' + predimages)
GS = pd.read_csv(path, names=['Id', 'ImageId'], skiprows=1)
FS = pd.DataFrame(GS)
count = 1
first = 0

#Loop target images
for imagetarget in FS.iterrows():
    idimage = imagetarget[1][0]
    IMagenID = imagetarget[1][1].strip()
   
    #Load result image 
    img, im_size, xfull_max, xfull_min, yfull_max, yfull_min = loadimagefase2(IMagenID)
    x_scaler, y_scaler, w, h = get_scalers(im_size, xfull_max, xfull_min, yfull_max, yfull_min)

    #Improve image
    ret3,img = cv2.threshold(img,200,255,cv2.THRESH_BINARY)
    del ret3
    print(img.shape)

    #Morphology close
    kernel = np.ones((11,11),np.uint8)
    img = cv2.morphologyEx(img, cv2.MORPH_CLOSE, kernel)
    del kernel
    print(img.shape)

    # Skeleton image
    img = skeletonize_3d(img/255)
    print("Img.Shape: ", img.shape)

    # Quit if image is empty:
    valmax = np.amax(img)
    print("MAx value: ", valmax)
    if (valmax == 0): 
        message = 'Error: Image and AOI do not overlap or Null output'
        statuscode = 6
        updatemessage(0, message, statuscode)
        quit()

    # SAve Skeleton to dowload folder
    clases = 1
    print("ImgMax: ", np.amax(img))
    img = img * 255 
    print("ImgMax: ", np.amax(img))
    linerasterpath = savetiff2(src, img, xfull_min,yfull_min,xfull_max,yfull_max, h, w, IMagenID, clases, process_id) 

    # Find lines
    print("Start line loops")
    cellsize = 250
    points = runlines(img, im_size, cellsize)
    print("Points found: ", len(points))

    if (len(points) == 0): 
        message = 'Error: No lines / points within image. Verify data.'
        statuscode = 6
        updatemessage(0, message, statuscode)
        quit()

    #Scale points:
    print("Scale points:")
    sizescaler = float(((pixelSizeX+pixelSizeY)/2)/0.1)
    print("  Size Scaler: ", sizescaler)
    datafull = scalepoint(points, x_scaler, y_scaler, w, h, sizescaler)
    print("  Scaled Points: ", len(datafull))

    # Create shapefile
    project_epsg = project_epsg
    #basename0 = "laboreo_m" + str(model_id) + "_im_" + str(IMagenID.rsplit('.', 1)[0])
    basename0 = "m" + str(model_id) + "_im_" + str(IMagenID.rsplit('.', 1)[0])

    shape_name = basename0 + ".shp"
    shapepath = os.path.abspath(basepath + "/download/")
    aoishape = shapefilepath
    fullshapepath, aoi_shapefile = createshapefile(datafull, project_epsg, shapepath, shape_name, aoishape)

    # Zip point shapefile
    zipfolder = shapepath
    basename1 = IMagenID.rsplit('.', 1)[0]
    filepath = os.path.abspath(basepath + "/download/" + basename1)
    zip(shapepath, filepath, basename0)

    # Zip AOI
    if (shape_set_up == 1):
        filepath_0 = "/download/aoi_" + str(IMagenID.rsplit('.', 1)[0])
        filepath = os.path.abspath(basepath + filepath_0)
        basenameaoi = "aoi_" + basename0
        zip(shapepath, filepath, basenameaoi)

    count = count + 1            
    print("-------------------------------------------------------------------------------------")

print(" ## Finish final prediction phase#")

#Delete Temp Files
file_path = os.path.abspath(temppath)
for the_file in os.listdir(file_path):
    file_path = os.path.join(file_path, the_file)
    try:
        if os.path.isfile(file_path):
            os.unlink(file_path)
        elif os.path.isdir(file_path): shutil.rmtree(file_path)
    except Exception as e:
        print(e)

###############################################################################################################
###############################################################################################################
#Update Table
message = 'Process started (3/3): Writing data to Database'
status = 4
updatemessage(0, message, status)


#Create PostGIS table from Shapefile
#Get Layer CRS
postgis_epsg = project_epsg
zipfilepath = shapepath + "/" + basename0 + ".shp"
tablename =  "p" + str(process_id) + "_im_" + str(basename1)

#Shorten name for PostGis Table: Max 60 characters
tablename_len = len(tablename)
if(tablename_len>58):
    tablename = tablename[:58]

print("Zipfilepath: ", zipfilepath)
print("tbalename: ", tablename)
cmd = 'shp2pgsql -s ' + postgis_epsg + ' ' + zipfilepath + ' ' + str(username) + '.' + tablename + '| psql -h localhost -d keras -U postgres'
Popen(cmd, shell=True).communicate()
print ("done creating POstGIS Table")


#Create Geoserver Layer
workspace = cat.get_workspace('myflaskapp')
store_name = "user_" + str(username)
data_store = cat.get_store(store_name, workspace)
native_crs = 'EPSG:'+postgis_epsg
catname =  (tablename).lower()
ft = cat.publish_featuretype(name=(catname) , store=data_store, native_crs=native_crs, srs=native_crs)
cat.save(ft)
print ("done creating Geoserver data")

#Create Geoserver TIFF for Lines Raster
print("Create pyramids for: ", linerasterpath)
cmd = 'gdaladdo -r average ' + linerasterpath + ' 2 4 8 16 32 64 128'
Popen(cmd, shell=True).communicate()

ws = cat.get_workspace("myflaskapp")
geoservername = "user_" + username + "_" + tablename
cat.create_coveragestore(name=geoservername, data=str(linerasterpath), workspace=ws, overwrite=True)
print ("done creating Geoserver Store for line raster")

# Delete files from Dowload except zip & tiff
def deletesownload(file_path):
    for the_file in os.listdir(file_path):
        basic_file_path = os.path.join(file_path, the_file)
        try:
            if os.path.isfile(basic_file_path):
                if basic_file_path.endswith(".zip"):
                    print("Do not delete")
                elif basic_file_path.endswith(".tif"):
                    print("Do not delete")
                else:
                    #print("remove")
                    os.remove(basic_file_path)
            #elif os.path.isdir(basic_file_path): shutil.rmtree(basic_file_path)
        except Exception as e:
            print(e)

path = os.path.abspath(basepath + "/download/")
deletesownload(path)

#Put new files in process database

#Postgis Table
cur.execute("INSERT INTO process_gen_files(process_id, username, file_name, postgis, geoserver_layer, geoserver_store) VALUES(%s, %s, %s, %s, %s, %s)",(process_id, str(username), tablename, 1, 0, 0))
db.commit()

#Geoserver Store for shapefile
cur.execute("INSERT INTO process_gen_files(process_id, username, file_name, postgis, geoserver_layer, geoserver_store) VALUES(%s, %s, %s, %s, %s, %s)",(process_id, str(username), catname, 0, 1, 0))
db.commit()

#Geoserver store for line Raster
cur.execute("INSERT INTO process_gen_files(process_id, username, file_name, postgis, geoserver_layer, geoserver_store) VALUES(%s, %s, %s, %s, %s, %s)",(process_id, str(username), geoservername, 0, 1, 0))
db.commit()

#Base image to display results
imagename = 'user_' + str(username) +  '_raster_' + basename1
cur.execute("INSERT INTO process_gen_files(process_id, username, file_name, base_image) VALUES(%s, %s, %s, %s)",(process_id, str(username), imagename, 1))
db.commit()


#Proces Done and Close Connection
message = 'Process Done!'
statuscode = 1
updatemessage(0, message, statuscode)


#Add task_id to table
ts = time.time()
st = datetime.datetime.fromtimestamp(ts).strftime('%Y-%m-%d %H:%M:%S')
cur.execute("UPDATE process_server SET process_end =%s WHERE id=%s",(st, process_id))
db.commit()
cur.close()